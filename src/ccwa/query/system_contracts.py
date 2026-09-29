# feature_ids: APP-03, NFR-07
"""Native-authorized diagnostic paths and verified local instance directory."""
from ccwa.core.schema import object_schema
from ccwa.query.registry import OperationSpec

PEER_RECORDING_STATES = ("stopped", "starting", "recording", "stopping", "faulted", "unknown")


def register_system(registry, handler, stop):
    text, nulltext = {"type": "string"}, {"type": ["string", "null"]}
    instance = object_schema({"instance_id": text, "boot_id": text, "pid": {"type": "integer"},
        "port": {"type": "integer"}, "version": nulltext, "started_at": nulltext,
        "recording_state": {"enum": [None, *PEER_RECORDING_STATES]},
        "active_connections": {"type": ["integer", "null"], "minimum": 0},
        "active_lines": {"type": ["integer", "null"], "minimum": 0},
        "status": {"enum": ["online", "unreachable", "unchecked"]}, "current": {"type": "boolean"}})
    result = object_schema({"home": text, "logs": text, "discovery_home": text,
        "platform": text, "python_version": text, "sqlite_version": text,
        "instances": {"type": "array", "items": instance, "maxItems": 256},
        "truncated": {"type": "boolean"}})
    registry.register(OperationSpec("ui.system.info", "GET", "/api/ui/system", "Inspect this application's directories and bounded local discovery.",
        ("APP-03",), (), object_schema({}), result, audience="ui", capability="ui", formats=("json",)), handler)
    revision = {"type": "integer", "minimum": 0}
    registry.register(OperationSpec("ui.service.stop", "POST", "/api/ui/service/stop",
        "Stop an idle service after recording stops and every forwarding line is released.",
        ("APP-03", "NFR-07"), (), object_schema({}), object_schema({"state": {"const": "draining"},
            "boot_id": {"type": "string", "format": "uuid"}, "runtime_revision": revision}),
        audience="ui", capability="ui", formats=("json",), effect="write", idempotency="required",
        input_schema=object_schema({"expected_runtime_revision": revision})), stop)
