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
import re
import sys
import tempfile
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.query.registry import Registry, build_registry


def _registry():
    # Metadata/help never invokes runtime_handler or touches the user's home.
    from ccwa.app.runtime import runtime_schema
    from ccwa.app.recording import session_schema
    from ccwa.query.capture_contracts import register_capture
    from ccwa.query.read_contracts import register_reads
    from ccwa.query.job_contracts import register_jobs
    from ccwa.query.settings_contracts import register_settings
    from ccwa.query.timeline_contracts import register_timeline
    from ccwa.query.thread_contracts import register_threads
    from ccwa.query.management_contracts import register_management
    from ccwa.query.snapshot_reads import register_snapshot_reads
    from ccwa.query.usage import register_usage
    from ccwa.query.storage_catalog import register_storage_catalog
    from ccwa.query.model_contracts import register_models
    from ccwa.query.analysis_contracts import register_analysis
    from ccwa.query.client_contracts import register_clients
    from ccwa.query.discovery_contracts import register_discovery
    from ccwa.query.update_contracts import register_updates
    from ccwa.query.system_contracts import register_system
    def unavailable():
        raise AppError("capability_unavailable", message="Start the service to query runtime")
    registry = build_registry(unavailable, runtime_schema=runtime_schema())
    register_capture(registry, runtime_schema(), session_schema(), lambda operation, arguments: unavailable())
    register_reads(registry, lambda operation, arguments: unavailable())
    register_jobs(registry, lambda operation, arguments: unavailable())
    register_settings(registry, lambda operation, arguments: unavailable(), lambda arguments: unavailable())
    register_updates(registry, lambda operation, arguments: unavailable(), lambda arguments: unavailable())
    register_system(registry, lambda arguments: unavailable(), lambda arguments: unavailable())
    register_timeline(registry, lambda operation, arguments: unavailable())
    register_threads(registry, lambda operation, arguments: unavailable())
    register_management(registry, lambda operation, arguments: unavailable(), rebuild_enabled=True)
    register_snapshot_reads(registry, lambda operation, arguments: unavailable())
    register_storage_catalog(registry, lambda arguments: unavailable())
    register_models(registry, lambda operation, arguments: unavailable(), lambda operation, arguments: unavailable())
    register_analysis(registry, lambda operation, arguments: unavailable())
    register_clients(registry, lambda operation, arguments: unavailable())
    register_discovery(registry, lambda operation, arguments: unavailable())
    register_usage(registry, lambda arguments: unavailable())
    return registry


def _parser(registry=None) -> argparse.ArgumentParser:
    if registry is None:
        registry = _registry()
    parser = argparse.ArgumentParser(description="CC Wire Analyzer 0.5 engineering preview",
                                     formatter_class=argparse.RawDescriptionHelpFormatter,
                                     epilog="Use help for the operation index, or help <operation_id> --json for its contract.")
    parser.add_argument("--ccwa-update-helper", nargs=2, metavar=("TICKET", "GUI_PID"), help=argparse.SUPPRESS)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command")
    help_parser = sub.add_parser("help", help="Registry-derived help; does not start a service")
    help_parser.add_argument("topic", nargs="?")
    help_parser.add_argument("--json", action="store_true")
    serve = sub.add_parser("serve", help="Start or attach to the isolated 0.5 service")
    serve.add_argument("--port", type=int)
    serve.add_argument("--test-mode", action="store_true")
    serve.add_argument("--test-root")
    serve.add_argument("--started-by", choices=("serve", "desktop"), default="serve")
    query = sub.add_parser("query", help="Call a registered shared GET operation")
    query.add_argument("operation")
    query.add_argument("--param", action="append", default=[], metavar="KEY=VALUE")
    fields = {}
    for spec in registry.specs():
        fields.update(spec.params_schema.get("properties", {}))
    for name, schema in fields.items():
        flags = list(dict.fromkeys(("--"+name.replace("_", "-"), "--"+name)))
        query.add_argument(*flags, action="append", dest="field_" + name,
                           help="Registered query parameter" + (" (repeatable)" if schema.get("type") == "array" else ""))
    for name in sorted({name for spec in registry.specs() for name in re.findall(r"\{([a-z_]+)\}", spec.path)}):
        if name not in fields:
            query.add_argument("--" + name, dest="path_" + name, help="Registered object identifier")
    sub.add_parser("instances", help="Verify local instance discovery records")
    schema = sub.add_parser("schema", help="Generate contracts from the registry")
    schema.add_argument("--format", choices=("json", "jsdoc"), default="json")
    invoke = sub.add_parser("invoke", help="Call a registered shared POST operation")
    invoke.add_argument("operation")
    invoke.add_argument("--json", dest="input_json", help="JSON input object; stdin when omitted")
    invoke.add_argument("--idempotency-key", help="Required UUID, reused only for retries of this input")
    for name in sorted({name for spec in registry.specs() if spec.method == "POST"
                        for name in re.findall(r"\{([a-z_]+)\}", spec.path)}):
        invoke.add_argument("--" + name, dest="path_" + name, help="Registered object identifier")
    legacy = sub.add_parser("convert-legacy", help="Convert copies of 0.4 recordings into a verified new .ccwa bundle; never deletes inputs")
    legacy.add_argument("--input", action="append", required=True, help="JSONL, pack directory, .ccwa archive or .ccwz; repeat in original ingest order")
    legacy.add_argument("--output", required=True, help="New .ccwa output file")
    legacy.add_argument("--timezone", required=True, help="Source IANA timezone for old timestamps without an offset")
    return parser


async def _serve(config, resources) -> int:
    from ccwa.app.services import build_services
    services = build_services(config, resources)
    stop = asyncio.Event()
    services.on_shutdown = stop.set
    loop = asyncio.get_running_loop()
    previous = {}
    def stopped(signum, frame):
        loop.call_soon_threadsafe(stop.set)
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        value = getattr(signal, name, None)
        if value is not None:
            previous[value] = signal.signal(value, stopped)
    reason = "clean"
    try:
        result = await services.start()
        print(json.dumps(result), flush=True)
        if result["event"] == "ready":
            await stop.wait()
        return 0
    except BaseException:
        reason = "unclean"
        raise
    finally:
        await services.close(reason=reason)
        for value, handler in previous.items():
            signal.signal(value, handler)


async def _query(config, registry, operation: str, pairs: list[tuple[str, str]], path_values=None) -> int:
    import httpx
    from ccwa.app.discovery import verify
    from ccwa.app.files import read_json
    spec = registry.get(operation)
    if spec.audience != "shared" or spec.method != "GET":
        raise AppError("capability_required")
    from urllib.parse import quote
    path = spec.path
    for name in re.findall(r"\{([a-z_]+)\}", path):
        value = (path_values or {}).get(name)
        if value is None:
            supplied = [value for key, value in pairs if key == name]
            if len(supplied) == 1:
                value = supplied[0]
                pairs = [(key, value) for key, value in pairs if key != name]
        if not value:
            raise AppError("bad_parameter", details={"field": name, "reason": "object_id_required"})
        path = path.replace("{" + name + "}", quote(value, safe=""))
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
            response = await client.get(f"http://127.0.0.1:{current['port']}{path}", params=pairs)
    except httpx.HTTPError:
        return unavailable()
    if response.is_success and operation == "steps.raw":
        sys.stdout.buffer.write(response.content)
        sys.stdout.buffer.flush()
    else:
        print(response.text, file=sys.stdout if response.is_success else sys.stderr)
    if response.is_success:
        return 0
    try:
        return AppError(response.json()["error"]["code"]).cli_exit_code
    except (ValueError, KeyError, TypeError):
        return 1


async def _invoke(config, registry, operation, body, key, path_values=None):
    import httpx
    from ccwa.app.discovery import verify
    from ccwa.app.files import read_json
    spec = registry.get(operation)
    if spec.audience != "shared" or spec.method != "POST":
        raise AppError("capability_required")
    registry.validate_body(operation, body)
    from urllib.parse import quote
    path = spec.path
    for name in re.findall(r"\{([a-z_]+)\}", path):
        value = (path_values or {}).get(name)
        if not value:
            raise AppError("bad_parameter", details={"field": name, "reason": "object_id_required"})
        path = path.replace("{" + name + "}", quote(value, safe=""))
    from uuid import UUID
    try:
        if str(UUID(key)) != key.lower():
            raise ValueError
    except (ValueError, AttributeError):
        raise AppError("bad_parameter", details={"field": "Idempotency-Key", "reason": "uuid_required"}) from None
    current = await verify(read_json(config.home / "runtime.json"))
    if current is None:
        raise AppError("capability_unavailable", message="Service unavailable; run serve first")
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
            response = await client.post(f"http://127.0.0.1:{current['port']}{path}",
                                         json=body, headers={"Idempotency-Key": key})
    except httpx.HTTPError:
        raise AppError("capability_unavailable", message="Service unavailable; retry with the same idempotency key") from None
    print(response.text, file=sys.stdout if response.is_success else sys.stderr)
    return 0 if response.is_success else AppError(response.json()["error"]["code"]).cli_exit_code


def main(argv: list[str] | None = None) -> int:
    from ccwa.app.stdio import configure
    configure()
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        arguments = list(sys.argv[1:] if argv is None else argv)
        if arguments in (["--help"], ["-h"]) or arguments[:1] == ["help"]:
            from ccwa.query.guide import static_guide
            from ccwa.query.render import render
            parser = argparse.ArgumentParser(prog="ccwa help")
            parser.add_argument("topic", nargs="?")
            parser.add_argument("--json", action="store_true")
            help_args = parser.parse_args([] if arguments[0] != "help" else arguments[1:])
            if help_args.topic is not None:
                data = _registry().help(help_args.topic)
            else:
                try:
                    data = _registry().help()
                except Exception:
                    data = static_guide()
            print(render(data, "json" if help_args.json else "markdown"), end="\n")
            return 0
        # Only these commands consume dynamic fields or export the contracts.
        # The service builds its own registry with live handlers at startup.
        registry = _registry() if arguments and arguments[0] in {"query", "invoke", "schema"} else Registry()
        args = _parser(registry).parse_args(arguments)
        if (args.worker and not args.ccwa_update_helper) or (args.ccwa_update_helper and args.command is not None):
            raise AppError("bad_parameter", details={"reason": "invalid_update_helper_invocation"})
        if args.command == "schema":
            print(json.dumps(registry.export_schema(), ensure_ascii=False) if args.format == "json" else registry.export_jsdoc())
            return 0
        if args.command == "invoke" and args.operation.startswith("ui."):
            raise AppError("capability_required")
        if args.command == "convert-legacy":
            from ccwa.app.migration import convert_legacy
            print(json.dumps(convert_legacy(args.input, args.output, timezone=args.timezone), ensure_ascii=False))
            return 0
        from ccwa.app.config import load_config
        config = load_config(os.environ, user_home=Path.home(), temp_home=Path(tempfile.gettempdir()),
                             test_mode=getattr(args, "test_mode", False),
                             test_root=getattr(args, "test_root", None), port=getattr(args, "port", None))
        if args.ccwa_update_helper:
            from ccwa.app.update_journal import canonical
            from ccwa.app.desktop_update import run_helper
            ticket, pid = args.ccwa_update_helper
            canonical(ticket)
            if not pid.isascii() or not pid.isdigit() or int(pid) <= 0:
                raise AppError("bad_parameter", details={"reason": "invalid_gui_pid"})
            return run_helper(config, ticket, int(pid), worker=args.worker)
        if args.command is None:
            from ccwa.app.desktop import run_desktop
            return run_desktop(config)
        if args.command == "serve":
            from dataclasses import replace
            config = replace(config, mode=args.started_by)
            from ccwa.app.resources import load_resources
            return asyncio.run(_serve(config, load_resources(Path(__file__).resolve().parents[1] / "_version.py")))
        if args.command == "instances":
            from ccwa.app.discovery import discover
            print(json.dumps(asyncio.run(discover(config.discovery_home)), ensure_ascii=False))
            return 0
        if args.command == "invoke":
            spec = registry.get(args.operation)
            if spec.audience != "shared" or spec.method != "POST":
                raise AppError("capability_required")
            try:
                value = args.input_json if args.input_json is not None else sys.stdin.read(65537)
                if len(value.encode("utf-8")) > 65536:
                    raise AppError("input_too_large")
                body = json.loads(value)
            except (ValueError, UnicodeError):
                raise AppError("bad_parameter", details={"field": "body", "reason": "invalid_json"}) from None
            paths = {name[5:]: value for name, value in vars(args).items() if name.startswith("path_") and value}
            return asyncio.run(_invoke(config, registry, args.operation, body, args.idempotency_key, paths))
        pairs = []
        for item in args.param:
            key, separator, value = item.partition("=")
            if not separator:
                raise AppError("bad_parameter", details={"field": "param", "reason": "key_value_required"})
            pairs.append((key, value))
        for key, values in vars(args).items():
            if key.startswith("field_") and values is not None:
                pairs.extend((key[6:], value) for value in values)
        paths = {key[5:]: value for key, value in vars(args).items() if key.startswith("path_") and value is not None}
        return asyncio.run(_query(config, registry, args.operation, pairs, paths))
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
