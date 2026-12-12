# feature_ids: REC-01, REC-05, REC-09, NFR-03, NFR-04
"""Stream wire bytes with network backpressure; recorder calls never await disk."""
import asyncio
from datetime import datetime, timezone
import logging
import time

from ccwa.core.errors import AppError
from ccwa.proxy.guards import check_target
from ccwa.proxy.headers import recording_headers, recording_target, transport_headers


class Forwarder:
    def __init__(self, routes, recorder, listeners, changed, *, tls=True, observed=None):
        self.routes, self.recorder = routes, recorder
        self.listeners, self.changed = listeners, changed
        self.client = None
        self.active = 0
        self.tls = tls
        self.observed = observed

    async def start(self) -> None:
        import httpx
        from http.cookiejar import CookieJar, DefaultCookiePolicy
        # Pool connections, never cookies. Explicit Cookie and Set-Cookie fields
        # remain ordinary forwarded headers owned by the two endpoints.
        cookies = CookieJar(policy=DefaultCookiePolicy(allowed_domains=()))
        self.client = httpx.AsyncClient(cookies=cookies, trust_env=False, follow_redirects=False, verify=self.tls,
            timeout=httpx.Timeout(connect=10, write=60, pool=5, read=180),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=32))

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    async def forward(self, request):
        import httpx
        from aiohttp import web
        from multidict import CIMultiDict

        if self.active >= 64:
            raise AppError("busy", message="Proxy connection capacity reached")
        line = self.routes.resolve(request.match_info["line_id"])
        if request.match_info["provider_hint"] != line.provider_hint:
            raise AppError("not_found")
        authority, raw_path = line.target(request.raw_path)
        if self.observed is not None:
            # Observation is auxiliary: a broken callback or odd path bytes must
            # never fail the forwarded request (NFR-04). Diagnostics surface via
            # clients.last_error as client_observation_failed.
            try:
                self.observed(line.line_id, user_agent=request.headers.get("User-Agent", ""),
                              path=raw_path.decode("ascii", "replace"))
            except Exception:
                logging.getLogger(__name__).exception("client observation failed; forwarding continues")
        self.active += 1
        self.routes.connections[line.line_id] += 1
        self.changed()
        handle = None
        upstream = None
        downstream = None
        status = None
        terminal = "normal"
        first_ns = time.monotonic_ns()
        started_at = datetime.now(timezone.utc).isoformat()
        seen = {"request": 0, "response": 0}
        timing = {"request_started_ns": first_ns}
        try:
            # Reserve capacity before asynchronous DNS, so a burst cannot exceed
            # 64 while target checks are suspended. Freeze ownership afterwards.
            await check_target(line, self.listeners())
            line = self.routes.resolve(line.line_id)
            if line.capture_enabled:
                handle = self.recorder.begin({
                    "line_id": line.line_id, "method": request.method,
                    "launch_id": line.launch_id,
                    "path": recording_target(raw_path), "upstream_safe": authority,
                    "client_hint": line.client, "provider_hint": line.provider_hint,
                    "request_headers": recording_headers(list(request.raw_headers)),
                    "started_at": started_at,
                    "started_mono_ns": first_ns,
                    "recording_session_id": line.recording_session_id,
                    "control_session_id": line.control_session_id})

            async def upload():
                async for data in request.content.iter_chunked(65536):
                    now = time.monotonic_ns()
                    seen["request"] += len(data)
                    self.recorder.offer(handle, "request", data, now)
                    yield data
                timing["request_finished_ns"] = time.monotonic_ns()
                self.recorder.event(handle, "request_body_end", mono_ns=timing["request_finished_ns"])
                self.recorder.event(handle, "upstream_send_end", mono_ns=timing["request_finished_ns"])

            url = httpx.URL(authority).copy_with(raw_path=raw_path)
            headers = transport_headers(list(request.raw_headers), request=True)
            content = upload() if request.can_read_body else b""
            if not request.can_read_body:
                timing["request_finished_ns"] = time.monotonic_ns()
                self.recorder.event(handle, "request_body_end", mono_ns=timing["request_finished_ns"])
                self.recorder.event(handle, "upstream_send_end", mono_ns=timing["request_finished_ns"])
            outgoing = self.client.build_request(request.method, url, headers=headers, content=content)
            # HTTPX supplies a default User-Agent and Accept; remove only defaults.
            for name in ("user-agent", "accept"):
                if name not in request.headers:
                    outgoing.headers.pop(name, None)
            upstream = await self.client.send(outgoing, stream=True)
            status = upstream.status_code
            timing["response_headers_ns"] = time.monotonic_ns()
            self.recorder.event(handle, "response_headers", {"status_code": status},
                                headers=recording_headers(upstream.headers.raw),
                                mono_ns=timing["response_headers_ns"])
            response_headers = CIMultiDict()
            for key, value in transport_headers(upstream.headers.raw):
                response_headers.add(key.decode("latin1"), value.decode("latin1"))
            downstream = web.StreamResponse(status=status, headers=response_headers)
            await downstream.prepare(request)
            async for data in upstream.aiter_raw():
                for offset in range(0, len(data), 65536):
                    part = data[offset:offset+65536]
                    now = time.monotonic_ns()
                    if "response_first_byte_ns" not in timing:
                        timing["response_first_byte_ns"] = now
                        self.recorder.event(handle, "response_first_byte", mono_ns=now)
                    timing["response_last_byte_ns"] = now
                    seen["response"] += len(part)
                    self.recorder.offer(handle, "response", part, now)
                    await downstream.write(part)
            timing["response_finished_ns"] = time.monotonic_ns()
            if "response_last_byte_ns" in timing:
                self.recorder.event(handle, "response_last_byte", mono_ns=timing["response_last_byte_ns"])
            await downstream.write_eof()
            return downstream
        except asyncio.CancelledError:
            terminal = "cancelled"
            raise
        except (ConnectionError, OSError, httpx.HTTPError) as error:
            terminal = ("read_timeout" if isinstance(error, httpx.ReadTimeout) else
                        "write_timeout" if isinstance(error, httpx.WriteTimeout) else
                        "connect_error" if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)) else
                        "cancelled" if isinstance(error, ConnectionResetError) else "protocol_io_error")
            if downstream is not None and downstream.prepared:
                # Do not add a JSON error or a successful terminating chunk.
                if request.transport is not None:
                    request.transport.abort()
                return downstream
            raise AppError("upstream_unavailable") from None
        finally:
            try:
                if upstream is not None:
                    await upstream.aclose()
            finally:
                self.recorder.finish(handle, {"transport_end": terminal, "status_code": status,
                    "request_seen": seen["request"], "response_seen": seen["response"],
                    "timing": timing}, transport_end=terminal, status_code=status)
                self.active -= 1
                self.routes.connections[line.line_id] -= 1
                self.changed()
