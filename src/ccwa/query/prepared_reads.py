# feature_ids: APP-04, NFR-04, NFR-11
"""Return small prepared queries in one call without blocking the event loop."""
import asyncio
from urllib.parse import parse_qs, urlsplit


async def execute_prepared(read, operation, arguments, jobs, *, timeout=4):
    result = await asyncio.to_thread(read, operation, arguments)
    job = result.get("data", {}).get("job") if isinstance(result, dict) else None
    link = result.get("next", {}).get("page") if isinstance(result, dict) else None
    if not job or not link or jobs is None:
        return result
    # A larger query still returns its explicit job and the original frozen
    # continuation. Waiting never starts a second query or changes its scope.
    deadline = asyncio.get_running_loop().time()+timeout
    while asyncio.get_running_loop().time() < deadline:
        current = await asyncio.to_thread(jobs.get, job["job_id"])
        terminal = current["state"] in {"succeeded", "failed", "cancelled", "interrupted"}
        if terminal or current.get("phase") == "project":
            cursor = parse_qs(urlsplit(link).query)["cursor"][0]
            candidate = await asyncio.to_thread(read, operation, {
                "cursor": cursor, "_context": arguments.get("_context", {})})
            if terminal or "job" not in candidate.get("data", {}):
                return candidate
        await asyncio.sleep(.1)
    return result
