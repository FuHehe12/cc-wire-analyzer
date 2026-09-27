# feature_ids: REC-07, TOOL-03, NFR-07
"""UI-only byte transfer adapters with bounded upload and durable chunk identity."""
import asyncio
import hashlib
import re
from uuid import uuid4
from urllib.parse import quote, unquote

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import parse_uuid
from ccwa.app.runtime import envelope


async def transfer_response(request, services, operation):
    from aiohttp import web
    transfers = services.capture.management.transfers
    if request.query_string:
        raise bad_parameter("query", "unexpected_parameter")
    if operation == "ui.downloads.get":
        value = await asyncio.to_thread(transfers.download, request.match_info["id"])
        response = web.FileResponse(value["path"])
        response.headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(value["filename"], safe="")
        response.headers["X-Content-SHA256"] = value["sha256"]
        response.headers["Content-Type"] = "application/octet-stream"
        return response
    if request.content_type != "application/octet-stream":
        raise bad_parameter("Content-Type", "binary_body_required")
    def header(name, *, required=False):
        values = request.headers.getall(name, [])
        if len(values) > 1 or (required and len(values) != 1):
            raise bad_parameter(name, "one_header_required")
        return values[0] if values else None
    key = str(parse_uuid(header("Idempotency-Key", required=True), "Idempotency-Key"))
    fields = services.registry.get(operation).input_headers
    upload_id = str(parse_uuid(header(fields["upload_id"]) or key, "upload_id"))
    chunk_range = header(fields["content_range"], required=True)
    checksum = header(fields["chunk_sha256"], required=True)
    encoded = header(fields["filename"]) or ""
    try:
        if not encoded.isascii() or re.search(r"%(?![0-9A-Fa-f]{2})", encoded):
            raise ValueError("Invalid percent encoding")
        filename = unquote(encoded, encoding="utf-8", errors="strict")
    except (ValueError, UnicodeError):
        raise bad_parameter("filename", "percent_encoded_utf8_required") from None
    data = await request.read()
    if len(data) > 1024*1024:
        raise AppError("input_too_large")
    if hashlib.sha256(data).hexdigest() != checksum:
        raise AppError("integrity_failed")
    artifacts = services.capture.artifacts
    inputs = {"upload_id": upload_id, "content_range": chunk_range, "chunk_sha256": checksum, "filename": filename}
    services.registry.validate_body(operation, inputs)
    reservation = await asyncio.to_thread(artifacts.idem_begin, "ui", operation, key, inputs)
    if reservation.state == "replay":
        reply = reservation.response
    else:
        if reservation.state != "owner":
            raise AppError("outcome_unknown" if reservation.state == "outcome_unknown" else "busy")
        try:
            result = await asyncio.to_thread(transfers.upload_chunk, upload_id, chunk_range, checksum, data, filename=filename)
            reply = {"status": 200, "data": result}
        except AppError as error:
            reply = {"status": error.http_status, "error": error.to_dict(str(uuid4()))}
        except BaseException:
            await asyncio.shield(asyncio.to_thread(artifacts.idem_unknown, reservation))
            raise
        await asyncio.to_thread(artifacts.idem_complete, reservation, reply)
    return web.json_response(reply["error"] if "error" in reply else envelope(reply["data"]), status=reply["status"])
