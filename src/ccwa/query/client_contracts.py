# feature_ids: CON-01, TOOL-06, APP-04, NFR-07
"""Client operations expose registered identities and local history only."""
from ccwa.core.schema import object_schema
from ccwa.query.registry import OperationSpec


def register_clients(registry, handler):
    text = {"type": "string"}
    nullable = {"type": ["string", "null"]}
    flag = {"type": "boolean"}
    count = {"type": "integer", "minimum": 0}
    uuid = {"type": "string", "format": "uuid"}
    empty = object_schema({}, [])
    record = object_schema({"launch_id": uuid, "client": text, "client_version": text,
        "line_ids": {"type": "array", "items": uuid}, "pid": {"type": ["integer", "null"]},
        "process_started_at": nullable, "state": text, "exit_code": {"type": ["integer", "null"]},
        "observation": object_schema({"client": text, "version": nullable, "protocol": nullable}, [])})
    installed = object_schema({"client": text, "version": nullable, "executable_id": nullable,
        "platform": text, "verified": flag, "installed": flag})
    profile = object_schema({"profile_id": uuid, "client": text, "executable_id": text,
        "cwd_token": text, "client_profile": nullable, "capture": flag})
    finding = object_schema({"code": text, "severity": {"enum": ["info", "warning", "error"]},
        "message_key": text, "evidence_safe": {"type": "object"}, "remediation_action": {"type": ["object", "null"]}, "requires_restart": flag})
    health = object_schema({"client": text, "observed_config_revision": nullable, "checked_at": text,
        "scope": {"enum": ["configuration_file", "local_configuration"]}, "findings": {"type": "array", "items": finding},
        "capability": {"enum": ["supported", "unsupported_checks"]}, "coverage": {"type": "object"}})
    history = object_schema({"history_id": uuid, "recorded_at": text, "upstream_host": nullable,
        "model": nullable, "credential_configured": flag, "fields": {"type": "array", "items": text}})
    revision = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
    interrupted = object_schema({"plan_id": uuid, "client": nullable, "recorded_at": text,
        "state": {"enum": ["outcome_unknown"]}, "blocked": {"enum": [None, "active_line", "files_changed"]},
        "revision": revision})
    prepare = object_schema({"plan_id": uuid, "launch_id": uuid, "client": text, "client_version": text, "executable_id": text,
        "line_ids": {"type": "array", "items": uuid}, "upstream_summary": {"type": "array", "items": text},
        "warnings": {"type": "array", "items": text}, "expires_at": {"type": "number"}, "state": text})
    rows = [
        ("clients.list", "GET", "/api/clients", object_schema({"items": {"type": "array", "items": installed},
            "profiles": {"type": "array", "items": profile}, "launches": {"type": "array", "items": record}}), None),
        ("clients.health", "GET", "/api/clients/{name}/health", health, None),
        ("clients.history", "GET", "/api/clients/{name}/upstream-history", object_schema({"items": {"type": "array", "items": history}}), None),
        ("ui.directories.list", "GET", "/api/ui/directories", object_schema({"items": {"type": "array", "items":
            object_schema({"cwd_token": text, "label": text})}}), None),
        ("ui.clients.prepare", "POST", "/api/ui/clients/prepare", prepare, object_schema({"profile_id": uuid, "allow_unverified": flag}, ["profile_id"])),
        ("ui.clients.start", "POST", "/api/ui/clients/start", record, object_schema({"plan_id": uuid, "expected_runtime_revision": count})),
        ("ui.clients.interrupted", "GET", "/api/ui/clients/interrupted",
            object_schema({"items": {"type": "array", "items": interrupted}}), None),
        ("ui.clients.cleanup", "POST", "/api/ui/clients/cleanup", object_schema({"status": {"enum": ["cleaned"]}}),
            object_schema({"plan_id": uuid, "expected_revision": revision, "confirmed_exited": {"enum": [True]}})),
        ("clients.launch", "POST", "/api/clients/{name}/launch", record, object_schema({"profile_id": uuid, "expected_runtime_revision": count, "allow_unverified": flag}, ["profile_id", "expected_runtime_revision"])),
        ("clients.restore", "POST", "/api/clients/{name}/restore", object_schema({"status": text,
            "changed_fields": {"type": "array", "items": text}, "observed_config_revision": text, "requires_restart": flag}),
            object_schema({"history_id": uuid, "expected_revision": revision}))]
    for operation, method, path, output, body in rows:
        ui = operation.startswith("ui.")
        registry.register(OperationSpec(operation, method, path,
            "Use registered local client profiles and history; configuration reads never test external authentication.",
            ("CON-01", "TOOL-06"), () if ui or method == "POST" else ("Q-15",),
            object_schema({"format": {"enum": ["json", "markdown", "html"]}}, []) if method == "GET" else empty, output,
            audience="ui" if ui else "shared", capability="ui" if ui else None, input_schema=body,
            formats=("json",) if method == "POST" else ("json", "markdown", "html"),
            effect="write" if method == "POST" else "read", idempotency="required" if method == "POST" else "none", timeout_ms=30000),
            lambda args, op=operation: handler(op, args))
