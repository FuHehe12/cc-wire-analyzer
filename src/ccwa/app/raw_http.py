# feature_ids: REC-01, REC-04, NFR-07
"""Bounded original-byte ranges; offsets never refer to decoded text."""
import asyncio
import hashlib
import re
from urllib.parse import urlencode

from ccwa.core.errors import AppError
from ccwa.core.ids import decode_step_id


def read(store, step_id, direction, range_header, context=None):
    decode_step_id(step_id)
    record = store.project_at(step_id, context) if context else store.get_exchange(step_id)
    body = record["body"][direction]
    total = body["observed_end"]
    available = body["available_end"]
    limit = total if total is not None else available
    start, end = 0, min(limit, 1048576)
    if range_header is not None:
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", range_header)
        if match is None:
            raise AppError("range_invalid")
        start = int(match[1])
        end = int(match[2]) + 1 if match[2] else min(limit, start + 1048576)
        if start >= limit or end > limit or end <= start or end-start > 1048576:
            raise AppError("range_invalid", details={"maximum": 1048576, "observed_end": total})
    result = store.read_raw(step_id, direction, start, end, record["as_of_commit_seq"])
    tag = hashlib.sha256(f"{step_id}:{direction}:{result.as_of_commit_seq}".encode()).hexdigest()
    headers = {"Accept-Ranges": "bytes", "ETag": f'"{tag}"',
               "X-CCWA-Capture-State": result.capture_state, "X-CCWA-Fidelity": result.fidelity}
    if end > start:
        headers["Content-Range"] = f"bytes {start}-{end-1}/{total if total is not None else '*'}"
    if end < available:
        params = {"direction": direction}
        if context:
            params["snapshot_id"] = context["snapshot_id"]
        headers["Link"] = f'</api/steps/{step_id}/raw?{urlencode(params)}>; rel="next"; range="bytes={end}-{min(end+1048576, available)-1}"'
    return result.bytes, headers, 206 if end > start or range_header else 200


async def raw_response(request, services, arguments):
    from aiohttp import web
    ranges = request.headers.getall("Range", [])
    if len(ranges) > 1:
        raise AppError("range_invalid")
    context = await asyncio.to_thread(services.capture.derived.get_snapshot, arguments["snapshot_id"]) if arguments.get("snapshot_id") else None
    data, headers, status = await asyncio.to_thread(read, services.capture.store,
        request.match_info["id"], arguments["direction"], ranges[0] if ranges else None, context)
    return web.Response(body=data, status=status, headers=headers, content_type="application/octet-stream")
