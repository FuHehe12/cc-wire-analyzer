# feature_ids: APP-01, APP-02, NFR-07
"""Fixed-source update controls; callers never supply URLs or executable paths."""
from ccwa.core.schema import object_schema
from ccwa.query.registry import OperationSpec
from ccwa.query.job_contracts import job_schema


def register_updates(registry, handler, prepare):
    empty = object_schema({}, [])
    text, nulltext = {"type": "string"}, {"type": ["string", "null"]}
    status = object_schema({**{name: text for name in ("phase", "current_version", "notes", "release_page", "apply_reason")},
        **{name: nulltext for name in ("latest_version", "asset_name", "download_id", "job_id", "last_error", "last_error_reason", "install_phase", "install_error")},
        **{name: {"type": "boolean"} for name in ("has_update", "sha256_verified", "can_apply", "recovery_required")},
        **{name: {"type": "integer", "minimum": 0} for name in ("total_bytes", "downloaded_bytes")}})
    registry.register(OperationSpec("ui.update.status", "GET", "/api/ui/update", "Read update status; does not contact the network.",
        ("APP-01",), (), empty, status, audience="ui", capability="ui"), lambda args: handler("ui.update.status", args))
    registry.register(OperationSpec("ui.update.acknowledge", "POST", "/api/ui/update/acknowledge",
        "Acknowledge failed recovery; archive its journal and preserve application files.",
        ("APP-01",), (), empty, status, audience="ui", capability="ui", effect="write", idempotency="required",
        formats=("json",), input_schema=object_schema({"expected_install_error": nulltext})),
        lambda args: handler("ui.update.acknowledge", args))
    for action in ("check", "download"):
        name = "ui.update."+action
        registry.register(OperationSpec(name, "POST", "/api/ui/update/"+action, "Explicit fixed-source update "+action+".",
            ("APP-01",), (), empty, job_schema(), audience="ui", capability="ui", effect="write", idempotency="required",
            formats=("json",), input_schema=empty), lambda args, operation=name: handler(operation, args))
    registry.register(OperationSpec("ui.update.prepare", "POST", "/api/ui/update/prepare", "Quiesce a verified installed application for native replacement.",
        ("APP-01",), (), empty, object_schema({"ticket": text, "version": text, "download_id": text}), audience="ui", capability="ui",
        effect="write", idempotency="required", formats=("json",), input_schema=object_schema({
            "download_id": {"type": "string", "format": "uuid"}, "expected_runtime_revision": {"type": "integer", "minimum": 0}})), prepare)
