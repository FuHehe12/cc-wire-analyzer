# feature_ids: REC-01, REC-04, REC-05, CON-02, APP-04, NFR-07
"""Capture operation schemas shared by HTTP, CLI and generated help."""
from ccwa.core.schema import object_schema
from ccwa.query.registry import OperationSpec


def capture_specs(runtime: dict, session: dict) -> tuple[OperationSpec, ...]:
    text = {"type": "string"}
    nullable = {"type": ["string", "null"]}
    revision = {"type": "integer", "minimum": 0}
    line = object_schema({"line_id": text, "revision": revision, "upstream": text,
        "proxy_url": text, "provider_hint": text, "origin_kind": {"enum": ["manual", "launch", "takeover"]},
        "client": nullable, "client_version": nullable, "state": {"enum": ["active", "released"]},
        "capture_enabled": {"type": "boolean"}, "recording_session_id": nullable,
        "control_session_id": nullable, "forwarding_lease_id": text})
    form = object_schema({"upstream_url": {"type": "string", "minLength": 1, "maxLength": 8192},
        "provider_hint": {"type": "string", "pattern": "^[A-Za-z0-9._-]{1,128}$"},
        "origin_kind": {"enum": ["manual", "takeover"]},
        "client": {"type": "string", "maxLength": 128},
        "client_version": {"type": "string", "maxLength": 128}}, ["upstream_url"])
    inputs = {
        "ui.lines.save": form,
        "ui.lines.release": object_schema({"expected_runtime_revision": revision,
                                           "confirm_client_detached": {"const": True}}),
        "recording.start": object_schema({"mode": {"enum": ["manual", "takeover"]},
            "line_ids": {"type": "array", "items": {"type": "string", "format": "uuid"},
                         "minItems": 1, "maxItems": 64, "uniqueItems": True},
            "expected_runtime_revision": revision}),
        "recording.stop": object_schema({"expected_runtime_revision": revision})}
    rows = (
        ("ui.lines.save", "/api/ui/lines", "Register a manual upstream line.", line),
        ("ui.lines.release", "/api/ui/lines/{id}/release", "Release a line after the client has disconnected.", runtime),
        ("recording.start", "/api/recording/start", "Begin recording the selected lines.",
         object_schema({"session": session, "runtime": runtime})),
        ("recording.stop", "/api/recording/stop", "Stop all recording while forwarding continues.", runtime))
    listing = OperationSpec("ui.lines.list", "GET", "/api/ui/lines", "Read active saved lines and their recording ownership.",
        ("CON-02",), (), object_schema({}), object_schema({"items": {"type": "array", "items": line}}),
        audience="ui", capability="ui", formats=("json",))
    return (listing,) + tuple(OperationSpec(op, "POST", path, summary, ("REC-01", "CON-02"), (),
        object_schema({}, []), output, audience="ui" if op.startswith("ui.") else "shared",
        input_schema=inputs[op], formats=("json",), effect="write", idempotency="required",
        capability="ui" if op.startswith("ui.") else None) for op, path, summary, output in rows)


def register_capture(registry, runtime_schema: dict, session_schema: dict, handler):
    from ccwa.query.read_contracts import parameters
    for spec in capture_specs(runtime_schema, session_schema):
        def invoke(arguments, operation=spec.operation_id):
            return handler(operation, arguments)
        registry.register(spec, invoke)
    registry.register(OperationSpec("steps.raw", "GET", "/api/steps/{id}/raw",
        "Read original body bytes; direction is required and each range is at most 1 MiB.",
        ("REC-01",), ("Q-05", "Q-14"), object_schema({"direction": {"enum": ["request", "response"]},
            **{key: value for key, value in parameters()["properties"].items()
               if key in {"snapshot_id", "thread_id", "include_descendants", "launch_id", "line_id"}}}, ["direction"]),
        {"type": "string", "contentEncoding": "binary"}, formats=("json",)),
        lambda arguments: handler("steps.raw", arguments))
