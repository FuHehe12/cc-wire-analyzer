# feature_ids: APP-04, NFR-07, NFR-08
"""HTTP adapts the registry and internal control functions, with no domain I/O."""
import json
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.app.runtime import envelope


def make_application(services):
    from aiohttp import web

    @web.middleware
    async def errors(request, handler):
        request_id = str(uuid4())
        try:
            hosts = request.headers.getall("Host", [])
            valid_hosts = {f"127.0.0.1:{services.runtime.port}", f"localhost:{services.runtime.port}"}
            if len(hosts) != 1 or hosts[0] not in valid_hosts:
                raise AppError("origin_denied")
            origins = request.headers.getall("Origin", [])
            if origins and (len(origins) != 1 or origins[0] != f"http://{hosts[0]}"):
                raise AppError("origin_denied")
            response = await handler(request)
        except AppError as error:
            response = web.json_response(error.to_dict(request_id), status=error.http_status)
        except web.HTTPException as error:
            code = "not_found" if error.status == 404 else "input_too_large" if error.status == 413 else "bad_parameter"
            public = AppError(code)
            response = web.json_response(public.to_dict(request_id), status=public.http_status)
        except Exception:
            # Do not echo arbitrary upstream exceptions, local paths or credentials.
            services.report_error(request_id)
            error = AppError("internal")
            response = web.json_response(error.to_dict(request_id), status=error.http_status)
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    async def registered(request):
        spec = services.registry.by_route(request.method, request.path)
        result = services.registry.execute(spec.operation_id, list(request.query.items()))
        result = envelope(result)
        output_format = request.query.get("format", "json")
        if output_format == "json":
            return web.json_response(result)
        content_type = "text/html" if output_format == "html" else "text/markdown"
        response = web.Response(text=services.registry.render(result, output_format), content_type=content_type)
        if output_format == "html":
            response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        return response

    async def body(request) -> dict:
        if request.query_string or request.content_type != "application/json":
            raise AppError("bad_parameter", details={"field": "body", "reason": "json_body_required"})
        try:
            parsed = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise AppError("bad_parameter", details={"field": "body", "reason": "invalid_json"}) from None
        if not isinstance(parsed, dict):
            raise AppError("bad_parameter", details={"field": "body", "reason": "object_required"})
        return parsed

    async def exchange(request):
        return web.json_response(services.auth.exchange(await body(request)))

    async def session_action(request):
        if await body(request):
            raise AppError("bad_parameter", details={"field": "body", "reason": "empty_object_required"})
        tokens = request.headers.getall("X-CCWA-UI-Token", [])
        if len(tokens) != 1:
            raise AppError("capability_required")
        function = services.auth.heartbeat if request.path.endswith("/heartbeat") else services.auth.detach
        return web.json_response(function(tokens[0]))

    app = web.Application(middlewares=[errors], client_max_size=65536)
    for spec in services.registry.specs():
        app.router.add_route(spec.method, spec.path, registered)
    app.router.add_post("/internal/ui-session", exchange)
    if services.config.test_mode:
        app.router.add_post("/internal/test/ui-session", exchange)
    app.router.add_post("/internal/ui-session/heartbeat", session_action)
    app.router.add_post("/internal/ui-session/detach", session_action)
    return app
