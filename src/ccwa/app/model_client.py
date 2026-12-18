# feature_ids: TOOL-02, TOOL-06, NFR-07, NFR-08
"""Cancellable bounded model requests; credentials remain within this call."""
import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json

from ccwa.analysis.model_text import request, response
from ccwa.core.errors import AppError
from ccwa.proxy.guards import check_target
from ccwa.proxy.routes import parse_line
from ccwa.query.jobs import JobCancelled, JobInterrupted


def retry_delay(value):
    try:
        return min(30, max(0, float(value)))
    except (ValueError, TypeError):
        try:
            return min(30, max(0, (parsedate_to_datetime(value)-datetime.now(timezone.utc)).total_seconds()))
        except (ValueError, TypeError, OverflowError):
            return 1


class ModelClient:
    def __init__(self, tls, listeners, *, transport=None, request_timeout=180):
        self.tls, self.listeners, self.transport = tls, listeners, transport
        self.request_timeout = request_timeout

    async def send(self, profile, system, user, context, attempt):
        import httpx
        address, headers, body = request(profile, system, user)
        await check_target(parse_line({"upstream_url": address}), self.listeners())
        if address.startswith("https://opencode.ai/zen/go/"):
            # Route each analysis job consistently without sending its local ID.
            headers["User-Agent"] = "CCWA/0.5"
            headers["x-opencode-session"] = hashlib.sha256(("ccwa-go:" + context.job_id).encode()).hexdigest()
        async def perform():
            async with httpx.AsyncClient(verify=self.tls, trust_env=False, follow_redirects=False, transport=self.transport,
                    timeout=httpx.Timeout(connect=10, read=120, write=60, pool=5)) as client:
                for number in range(3):
                    attempt()  # durable increment immediately before each external attempt
                    async with client.stream("POST", address, headers=headers, json=body) as reply:
                        if reply.status_code in (429, 503) and number < 2:
                            delay = retry_delay(reply.headers.get("Retry-After"))
                            await reply.aclose()
                            await asyncio.sleep(delay)
                            continue
                        if reply.status_code != 200:
                            raise AppError("upstream_unavailable", details={"status": reply.status_code})
                        data = bytearray()
                        async for block in reply.aiter_bytes(65536):
                            data.extend(block)
                            if len(data) > 4*1024*1024:
                                raise AppError("upstream_unavailable", details={"reason": "response_size_limit"})
                        try:
                            value = json.loads(data)
                        except (ValueError, UnicodeError):
                            raise AppError("upstream_unavailable", details={"reason": "invalid_model_json"}) from None
                        return response(profile["protocol"], value)
        # Reasoning models can legitimately take over a minute before their
        # non-streaming response. Bound the whole operation as well as idle IO.
        task = asyncio.create_task(asyncio.wait_for(perform(), timeout=self.request_timeout))
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=.1)
                if task.done():
                    break  # Persist a known response even if cancellation raced it.
                if context.is_cancelled():
                    raise JobCancelled()
                if context.is_interrupted():
                    raise JobInterrupted()
            return await task
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise AppError("upstream_unavailable", details={"reason": "connection_failed"}, retryable=True) from None
        except asyncio.TimeoutError:
            raise AppError("outcome_unknown", details={"reason": "model_request_timeout"}) from None
        except httpx.HTTPError:
            # A request may have reached the model. Repeating it automatically
            # could bill twice; leave the segment for explicit outcome review.
            raise AppError("outcome_unknown", details={"reason": "model_connection_interrupted"}) from None
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
