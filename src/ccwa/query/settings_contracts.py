# feature_ids: APP-02, TOOL-02, CON-01, NFR-07
"""One settings schema for persisted preferences and every UI control."""
from ccwa.core.schema import object_schema
from ccwa.query.registry import OperationSpec
from ccwa.query.management_contracts import annotation_impact_schema

COLUMNS = ("started_at", "status", "client", "protocol", "provider", "model", "kind", "duration", "usage", "preview", "annotation", "upstream", "changes")


def model_schema(*, changes=False):
    props = {"profile_id": {"type": "string", "format": "uuid"},
        "name": {"type": "string", "minLength": 1, "maxLength": 128},
        "protocol": {"enum": ["messages", "chat", "responses"]},
        "model": {"type": "string", "minLength": 1, "maxLength": 512},
        "base_url": {"type": "string", "minLength": 1, "maxLength": 8192},
        "chunk_chars": {"type": "integer", "minimum": 500, "maximum": 16000},
        "concurrency": {"const": 1}}
    if changes:
        props.update({"secret_action": {"enum": ["keep", "replace", "clear"]},
                      "secret": {"type": "string", "maxLength": 8192}})
        return object_schema(props, [name for name in props if name != "secret"])
    return object_schema(props | {"configured": {"type": "boolean"}})


def settings_schema(*, changes=False):
    text = {"type": "string"}
    column = {"enum": list(COLUMNS)}
    requests = object_schema({"order": {"type": "array", "items": column, "minItems": len(COLUMNS), "maxItems": len(COLUMNS), "uniqueItems": True},
        "visible": {"type": "array", "items": column, "minItems": 1, "uniqueItems": True},
        "widths": {"type": "object", "propertyNames": column, "additionalProperties": {"type": "integer", "minimum": 48, "maximum": 1200}}})
    ranges = object_schema({"since": {"type": "string", "format": "date-time"},
        "until": {"type": "string", "format": "date-time"}, "timezone": text})
    props = {"appearance": {"enum": ["light", "dark", "system"]}, "language": {"enum": ["zh", "en", "ja"]},
        "translation": object_schema({"target_language": {"enum": ["zh", "en", "ja"]}}),
        "scale": {"enum": [80, 90, 100, 110, 125, 150, 175]},
        "display": object_schema({"density": {"enum": ["compact", "standard", "comfortable"]}, "text_size": {"enum": [13, 16, 20]},
            "columns": object_schema({"requests": requests}), "layout": object_schema({
                "list_fraction": {"type": "number", "minimum": .2, "maximum": .7},
                "part_tree_width": {"type": "integer", "minimum": 144, "maximum": 400}})}),
        "workspace": object_schema({"last_source": text, "last_view": {"enum": ["requests", "sessions", "timeline"]},
            "ranges_by_source": {"type": "object", "maxProperties": 256, "additionalProperties": ranges}}),
        "recording": object_schema({"auto_start": {"type": "boolean"}, "default_mode": {"enum": ["manual", "takeover"]},
            "line_ids": {"type": "array", "maxItems": 64, "uniqueItems": True, "items": {"type": "string", "format": "uuid"}}}),
        "retention": object_schema({"retention_days": {"type": "integer", "minimum": 0, "maximum": 36500},
            "cache_days": {"type": "integer", "minimum": 0, "maximum": 36500}}),
        "model_profiles": {"type": "array", "maxItems": 32, "items": model_schema(changes=changes)},
        "client_profiles": {"type": "array", "maxItems": 64, "items": object_schema({
            "profile_id": {"type": "string", "format": "uuid"}, "client": {"enum": ["claude", "opencode", "dsh"]},
            "executable_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "cwd_token": {"type": "string", "minLength": 1, "maxLength": 256},
            "client_profile": {"type": ["string", "null"], "maxLength": 256},
            "argv": {"type": "array", "maxItems": 32, "items": {"type": "string", "maxLength": 2048}},
            "capture": {"type": "boolean"},
            "upstreams": {"type": "object", "maxProperties": 32,
                "propertyNames": {"pattern": "^[A-Za-z0-9_.:-]{1,256}$"},
                "additionalProperties": {"type": "string", "maxLength": 8192}}})}}
    if not changes:
        props = {"schema_version": {"const": 2}, "revision": {"type": "integer", "minimum": 0}, **props}
    return object_schema(props, [] if changes else None)


def register_settings(registry, handler, retention_handler=None):
    empty = object_schema({}, [])
    registry.register(OperationSpec("ui.config.get", "GET", "/api/ui/config", "Read saved preferences without secret values.",
        ("APP-02",), (), empty, settings_schema(), audience="ui", capability="ui"),
        lambda arguments: handler("ui.config.get", arguments))
    registry.register(OperationSpec("ui.config.save", "POST", "/api/ui/config", "Save preferences with revision preconditions.",
        ("APP-02",), (), empty, settings_schema(), audience="ui", capability="ui", formats=("json",), effect="write", idempotency="required",
        input_schema=object_schema({"expected_revision": {"type": "integer", "minimum": 0}, "changes": settings_schema(changes=True),
            "retention_preview_token": {"type": "string", "format": "uuid"}}, ["expected_revision", "changes"])),
        lambda arguments: handler("ui.config.save", arguments))
    if retention_handler is not None:
        count = {"type": "integer", "minimum": 0}
        registry.register(OperationSpec("ui.retention.preview", "POST", "/api/ui/retention/preview",
            "Preview local days affected by a saved retention policy change.", ("REC-06", "APP-02"), (), empty,
            object_schema({"preview_token": {"type": "string", "format": "uuid"}, "retention_days": count,
                "settings_revision": count, "catalog_revision": count, "count": count, "bytes": count,
                "annotation_impact": annotation_impact_schema(),
                "first_day": {"type": ["string", "null"]}, "last_day": {"type": ["string", "null"]}, "expires_at": count}),
            audience="ui", capability="ui", formats=("json",), effect="write", idempotency="required",
            input_schema=object_schema({"expected_revision": count, "retention_days": {"type": "integer", "minimum": 0, "maximum": 36500}})), retention_handler)
