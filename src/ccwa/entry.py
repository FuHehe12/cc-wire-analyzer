# feature_ids: APP-03, APP-04, NFR-05, NFR-07
"""Parse CLI before reading configuration; never start a service for help."""
if __package__ != "ccwa":
    raise SystemExit("Use python src/main.py; package modules are not standalone entry points.")

import argparse
import asyncio
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.query.registry import build_registry


def _registry():
    # Metadata/help never invokes runtime_handler or touches the user's home.
    from ccwa.app.runtime import runtime_schema
    def unavailable():
        raise AppError("capability_unavailable", message="Start the service to query runtime")
    return build_registry(unavailable, runtime_schema=runtime_schema())


def _parser() -> argparse.ArgumentParser:
    registry = _registry()
    parser = argparse.ArgumentParser(description="CC Wire Analyzer 0.5 engineering preview",
                                     formatter_class=argparse.RawDescriptionHelpFormatter,
                                     epilog=registry.render(registry.help(), "markdown"))
    sub = parser.add_subparsers(dest="command")
    help_parser = sub.add_parser("help", help="Registry-derived help; does not start a service")
    help_parser.add_argument("topic", nargs="?")
    help_parser.add_argument("--json", action="store_true")
    serve = sub.add_parser("serve", help="Start or attach to the isolated 0.5 service")
    serve.add_argument("--port", type=int)
    serve.add_argument("--test-mode", action="store_true")
    serve.add_argument("--test-root")
    query = sub.add_parser("query", help="Call a registered shared GET operation")
    query.add_argument("operation")
    query.add_argument("--param", action="append", default=[], metavar="KEY=VALUE")
    fields = {}
    for spec in registry.specs():
        fields.update(spec.params_schema.get("properties", {}))
    for name, schema in fields.items():
        query.add_argument("--" + name, action="append", dest="field_" + name,
                           help="Registered query parameter" + (" (repeatable)" if schema.get("type") == "array" else ""))
    sub.add_parser("instances", help="Verify local instance discovery records")
    schema = sub.add_parser("schema", help="Generate contracts from the registry")
    schema.add_argument("--format", choices=("json", "jsdoc"), default="json")
    invoke = sub.add_parser("invoke", help="Shared writes become available in subsequent stages")
    invoke.add_argument("operation")
    return parser


async def _serve(config, resources) -> int:
    from ccwa.app.services import build_services
    services = build_services(config, resources)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    previous = {}
    def stopped(signum, frame):
        loop.call_soon_threadsafe(stop.set)
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        value = getattr(signal, name, None)
        if value is not None:
            previous[value] = signal.signal(value, stopped)
    try:
        result = await services.start()
        print(json.dumps(result), flush=True)
        if result["event"] == "ready":
            await stop.wait()
        return 0
    finally:
        await services.close()
        for value, handler in previous.items():
            signal.signal(value, handler)


async def _query(config, operation: str, pairs: list[tuple[str, str]]) -> int:
    import httpx
    from ccwa.app.discovery import verify
    from ccwa.app.files import read_json
    registry = _registry()
    spec = registry.get(operation)
    if spec.audience != "shared" or spec.method != "GET":
        raise AppError("capability_required")
    registry.validate_params(operation, pairs)
    def unavailable() -> int:
        error = AppError("capability_unavailable", message="Service unavailable; run serve first")
        print(json.dumps(error.to_dict(str(uuid4())), ensure_ascii=False), file=sys.stderr)
        return 3
    current = await verify(read_json(config.home / "runtime.json"))
    if current is None:
        return unavailable()
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=10, follow_redirects=False) as client:
            response = await client.get(f"http://127.0.0.1:{current['port']}{spec.path}", params=pairs)
    except httpx.HTTPError:
        return unavailable()
    print(response.text, file=sys.stdout if response.is_success else sys.stderr)
    if response.is_success:
        return 0
    try:
        return AppError(response.json()["error"]["code"]).cli_exit_code
    except (ValueError, KeyError, TypeError):
        return 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        args = _parser().parse_args(argv)
        if args.command is None:
            _parser().print_help()
            return 0
        registry = _registry()
        if args.command == "help":
            data = registry.help(args.topic)
            print(json.dumps(data, ensure_ascii=False) if args.json else registry.render(data, "markdown"))
            return 0
        if args.command == "schema":
            print(json.dumps(registry.export_schema(), ensure_ascii=False) if args.format == "json" else registry.export_jsdoc())
            return 0
        if args.command == "invoke":
            # There are no implemented shared writes yet; do not advertise fake routes.
            if args.operation.startswith("ui."):
                raise AppError("capability_required")
            raise AppError("capability_unavailable", message="Shared writes are not implemented in A0")
        from ccwa.app.config import load_config
        config = load_config(os.environ, user_home=Path.home(), temp_home=Path(tempfile.gettempdir()),
                             test_mode=getattr(args, "test_mode", False),
                             test_root=getattr(args, "test_root", None), port=getattr(args, "port", None))
        if args.command == "serve":
            from ccwa.app.resources import load_resources
            return asyncio.run(_serve(config, load_resources(Path(__file__).resolve().parents[1] / "_version.py")))
        if args.command == "instances":
            from ccwa.app.discovery import discover
            print(json.dumps(asyncio.run(discover(config.discovery_home)), ensure_ascii=False))
            return 0
        pairs = []
        for item in args.param:
            key, separator, value = item.partition("=")
            if not separator:
                raise AppError("bad_parameter", details={"field": "param", "reason": "key_value_required"})
            pairs.append((key, value))
        for key, values in vars(args).items():
            if key.startswith("field_") and values is not None:
                pairs.extend((key[6:], value) for value in values)
        return asyncio.run(_query(config, args.operation, pairs))
    except AppError as error:
        print(json.dumps(error.to_dict(str(uuid4())), ensure_ascii=False), file=sys.stderr)
        return error.cli_exit_code
    except (OSError, ValueError, KeyError):
        error = AppError("storage_unavailable", message="Runtime configuration or files cannot be used")
        print(json.dumps(error.to_dict(str(uuid4())), ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as cause:
        request_id = str(uuid4())
        print(json.dumps({"event": "startup_error", "type": type(cause).__name__, "request_id": request_id}), file=sys.stderr)
        print(json.dumps(AppError("internal").to_dict(request_id), ensure_ascii=False), file=sys.stderr)
        return 1
