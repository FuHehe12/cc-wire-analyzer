# feature_ids: APP-04, NFR-07, NFR-08
"""HTTP adapts the registry and internal control functions, with no domain I/O."""
import json
import time
from pathlib import Path
from uuid import uuid4
from urllib.parse import unquote_to_bytes

from ccwa.core.errors import AppError
from ccwa.core.schema import dumps
from ccwa.app.runtime import envelope
from ccwa.app.invoke import invoke
from ccwa.app.raw_http import raw_response
from ccwa.app.transfers_http import transfer_response


def make_application(services):
    from aiohttp import web
    from ccwa.app.html_browser import HtmlBrowser
    from ccwa.query.browser_samples import sample_observations
    browser = HtmlBrowser(services.registry, lambda: sample_observations(services.capture.reads))

    @web.middleware
    async def errors(request, handler):
        request_id = str(uuid4())
        started = time.perf_counter()
        try:
            hosts = request.headers.getall("Host", [])
            valid_hosts = {f"127.0.0.1:{services.runtime.port}", f"localhost:{services.runtime.port}"}
            if len(hosts) != 1 or hosts[0] not in valid_hosts:
                raise AppError("origin_denied")
            origins = request.headers.getall("Origin", [])
            if origins and (len(origins) != 1 or origins[0] != f"http://{hosts[0]}"):
                raise AppError("origin_denied")
            if services.updating and (request.path.startswith("/r/") or request.method == "POST" and not request.path.startswith("/internal/ui-session/")):
                raise AppError("busy", details={"reason": "update_in_progress"})
            reserved = request.path in ("/api/runtime", "/internal/ui-session/heartbeat", "/internal/ui-session/detach")
            managed = not reserved and not request.path.startswith("/r/")
            if managed and services.management_active >= 8:
                raise AppError("busy", message="Management request capacity reached")
            if managed:
                services.management_active += 1
            try:
                response = await handler(request)
            finally:
                if managed:
                    services.management_active -= 1
        except AppError as error:
            response = browser.error(request, error.to_dict(request_id), status=error.http_status) if browser.wants(request) else web.json_response(error.to_dict(request_id), status=error.http_status)
        except web.HTTPException as error:
            code = "not_found" if error.status == 404 else "input_too_large" if error.status == 413 else "bad_parameter"
            public = AppError(code)
            response = browser.error(request, public.to_dict(request_id), status=public.http_status) if browser.wants(request) else web.json_response(public.to_dict(request_id), status=public.http_status)
        except Exception:
            # Do not echo arbitrary upstream exceptions, local paths or credentials.
            services.report_error(request_id)
            error = AppError("internal")
            response = browser.error(request, error.to_dict(request_id), status=error.http_status) if browser.wants(request) else web.json_response(error.to_dict(request_id), status=error.http_status)
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        usage = services.usage
        if usage and request.path.startswith("/api/") and request.get("usage_audience", "shared") == "shared":
            payload = getattr(response, "body", None)
            truncated = request.get("usage_truncated", False)
            if isinstance(payload, bytes) and response.content_type == "application/json":
                try:
                    truncated = json.loads(payload).get("truncated") is True
                except (ValueError, AttributeError):
                    pass  # Malformed response remains a status-only usage record.
            names = set(request.query.keys()) | set(request.get("body_fields", ()))
            known = request.get("usage_fields", ())
            names = sorted({name if name in known else "<unknown>" for name in names})[:32]
            usage.record(operation_id=request.get("usage_operation", "unknown"), parameter_names=names,
                status=response.status, response_bytes=len(payload) if isinstance(payload, bytes) else response.content_length or 0,
                elapsed_ms=max(0, round((time.perf_counter()-started)*1000)), truncated=truncated, request_id=request_id)
        return response

    async def registered(request):
        spec = services.registry.by_route(request.method, request.path)
        request["usage_operation"] = spec.operation_id
        request["usage_audience"] = spec.audience
        request["usage_fields"] = set(spec.params_schema.get("properties", {})) | set((spec.input_schema or {}).get("properties", {}))
        try:
            unquote_to_bytes(request.rel_url.raw_query_string).decode("utf-8")
        except UnicodeDecodeError:
            raise AppError("bad_parameter", details={"field": "query", "reason": "utf8_required"}) from None
        tokens = request.headers.getall("X-CCWA-UI-Token", [])
        if len(tokens) > 1:
            raise AppError("capability_required")
        session = services.auth.require(tokens[0]) if tokens else None
        if spec.audience == "ui" and session is None:
            raise AppError("capability_required")
        if spec.operation_id in ("ui.upload", "ui.downloads.get"):
            return await transfer_response(request, services, spec.operation_id)
        context = {"owner": session.control_session_id if session else f"agent_shared:{services.runtime.boot_id}",
                   "principal": "ui" if session else "shared", "path": dict(request.match_info)}
        if spec.operation_id == "steps.raw":
            arguments = services.registry.validate_params(spec.operation_id, browser.parameters(request))
            return await raw_response(request, services, arguments)
        if request.method == "POST":
            keys = request.headers.getall("Idempotency-Key", [])
            if len(keys) != 1:
                raise AppError("bad_parameter", details={"field": "Idempotency-Key", "reason": "uuid_required"})
            reply = await invoke(services, spec, list(request.query.items()), await body(request), context, keys[0])
            if "error" in reply:
                return web.json_response(reply["error"], status=reply["status"])
            result = reply["data"]
        else:
            result = await services.registry.execute_call(spec.operation_id, browser.parameters(request), context=context)
        response_status = reply["status"] if request.method == "POST" else 200
        if not isinstance(result, dict) or not {"coverage", "snapshot_id", "as_of", "data", "next", "truncated"} <= result.keys():
            result = envelope(result)
        output_format = request.query.get("format", "json")
        request["usage_truncated"] = result["truncated"]
        data = result["data"]
        job = data.get("job") if isinstance(data, dict) else None
        if isinstance(data, dict) and (data.get("pending") is True or isinstance(job, dict)
                and job.get("state") in {"queued", "running", "cancelling"}):
            response_status = 202
        if output_format == "json":
            return web.json_response(result, dumps=dumps, status=response_status)
        if output_format == "html":
            return browser.response(request, result, operation_id=spec.operation_id, status=response_status)
        return web.Response(text=services.registry.render(result, output_format), content_type="text/markdown", status=response_status)

    async def body(request) -> dict:
        if request.query_string or request.content_type != "application/json":
            raise AppError("bad_parameter", details={"field": "body", "reason": "json_body_required"})
        if len(await request.read()) > 65536:
            raise AppError("input_too_large")
        try:
            parsed = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise AppError("bad_parameter", details={"field": "body", "reason": "invalid_json"}) from None
        if not isinstance(parsed, dict):
            raise AppError("bad_parameter", details={"field": "body", "reason": "object_required"})
        request["body_fields"] = tuple(parsed)
        return parsed

    async def exchange(request):
        session = services.auth.exchange(await body(request))
        if services.config.mode == "desktop":
            services.capture.clients.queue_auto_start(session["control_session_id"])
        return web.json_response(session)

    async def session_action(request):
        if await body(request):
            raise AppError("bad_parameter", details={"field": "body", "reason": "empty_object_required"})
        tokens = request.headers.getall("X-CCWA-UI-Token", [])
        if len(tokens) != 1:
            raise AppError("capability_required")
        function = services.auth.heartbeat if request.path.endswith("/heartbeat") else services.auth.detach
        result = function(tokens[0])
        if request.path.endswith("/detach"):
            await services.capture.restore_owner(result["control_session_id"])
        return web.json_response(result)

    app = web.Application(middlewares=[errors], client_max_size=1024*1024+1)
    browser.add_routes(app)
    # Fixed packaged resources only. No user-supplied filesystem paths.
    resource_root = Path(__file__).resolve().parents[2]
    async def workspace(request):
        response = web.FileResponse(resource_root / "templates" / "v05" / "index.html")
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'")
        return response
    app.router.add_get("/", workspace)
    app.router.add_get("/v05/", workspace)
    app.router.add_static("/static/", resource_root / "static", show_index=False, follow_symlinks=False)
    for spec in services.registry.specs():
        app.router.add_route(spec.method, spec.path, registered)
    app.router.add_post("/internal/ui-session", exchange)
    if services.config.test_mode:
        app.router.add_post("/internal/test/ui-session", exchange)
    app.router.add_post("/internal/ui-session/heartbeat", session_action)
    app.router.add_post("/internal/ui-session/detach", session_action)
    app.router.add_route("*", "/r/{line_id}/{provider_hint}/{suffix:.*}", services.capture.forwarder.forward)
    app.router.add_route("*", "/r/{line_id}/{provider_hint}", services.capture.forwarder.forward)
    return app
