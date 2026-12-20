# feature_ids: APP-04, NFR-07, NFR-08
"""JSON Schema definitions and explicit JSON-only serialization utilities."""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from ccwa.core.errors import ACTION_PARAMETERS, ERROR_CATALOG, _freeze_containers, _json_copy
from ccwa.core.scope import REQUEST_KINDS, STATUS_VALUES


def json_value(value: Any) -> Any:
    return _json_copy(value)


def freeze_json(value: Any) -> Any:
    return _freeze_containers(json_value(value))


def dumps(value: Any, *, pretty: bool = False) -> str:
    return json.dumps(json_value(value), ensure_ascii=False, allow_nan=False,
                      indent=2 if pretty else None,
                      separators=None if pretty else (",", ":"))


def object_schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False}


def public_definitions() -> dict[str, Any]:
    uuid = {"type": "string", "format": "uuid",
            "pattern": "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"}
    nullable_text = {"type": ["string", "null"]}
    scope_properties: dict[str, Any] = {
        "source": {"anyOf": [{"enum": ["local", "all"]}, uuid]},
        "since": {"type": ["string", "null"], "format": "date-time"},
        "until": {"type": ["string", "null"], "format": "date-time"},
        "session": nullable_text, "exclude_session": nullable_text,
        "client_session_id": nullable_text, "tool": nullable_text,
        "thread_id": nullable_text,
        "include_descendants": {"type": "boolean"},
        "launch_id": {"anyOf": [uuid, {"type": "null"}]},
        "line_id": {"anyOf": [uuid, {"type": "null"}]},
        "star": {"type": ["boolean", "null"]},
        "time_mode": {"enum": ["recent", "explicit", "all", "session", "object"]},
    }
    for name in ("client", "protocol", "provider", "model", "kind", "status"):
        item = {"type": "string", "minLength": 1, "maxLength": 1024}
        if name == "kind":
            item["enum"] = list(REQUEST_KINDS)
        if name == "status":
            item["enum"] = list(STATUS_VALUES)
        scope_properties[name] = {"type": "array", "items": item, "uniqueItems": True}
    action_variants = []
    action_identifier = {"type": "string", "minLength": 1, "maxLength": 256,
                         "pattern": "^[A-Za-z0-9_.-]+$"}
    parameter_types = {
        "retry_after_ms": {"type": "integer", "minimum": 0},
        "maximum": {"type": "integer", "minimum": 0},
        "available_ranges": {"type": "array", "items": {
            "type": "array", "items": {"type": "integer", "minimum": 0},
            "minItems": 2, "maxItems": 2}},
        "object_ref": object_schema({
            "type": {"enum": ["step", "snapshot", "source", "release", "upload", "job"]},
            "id": action_identifier}),
    }
    for kind, fields in ACTION_PARAMETERS.items():
        props = {name: parameter_types.get(name, action_identifier) for name in sorted(fields)}
        action_variants.append(object_schema({"kind": {"const": kind},
                                               "params": object_schema(props, [])}))
    return {
        "ExchangeKey": object_schema({"source_id": uuid, "exchange_id": uuid}),
        "DayRef": object_schema({"source_id": uuid, "day": {
            "type": "string", "format": "date", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}}),
        "StepId": {"type": "string", "pattern": "^st_[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$"},
        "Scope": object_schema(scope_properties),
        "PageRequest": object_schema({
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
            "max_bytes": {"type": "integer", "minimum": 1, "maximum": 1048576},
            "view": {"enum": ["summary", "outline", "full"]},
            "format": {"enum": ["json", "markdown", "html"]},
            "cursor": nullable_text, "snapshot_id": nullable_text}),
        "ErrorAction": {"oneOf": action_variants},
        "AppError": object_schema({"code": {"enum": list(ERROR_CATALOG)},
                                    "message": {"type": "string"}, "details": {"type": "object"},
                                    "retryable": {"type": "boolean"},
                                    "action": {"$ref": "#/$defs/ErrorAction"}}),
    }


def validate_json(schema: dict[str, Any], instance: Any) -> None:
    """Third-party imports happen only when an explicitly invoked operation runs."""
    from jsonschema import Draft202012Validator, FormatChecker
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(instance)


def check_schema(schema: dict[str, Any]) -> None:
    # Only operation definitions are shared. A mutated input gets a new key,
    # exceptions are never cached and validate_json still checks every value.
    _check_definition(dumps(schema))


@lru_cache(maxsize=128)
def _check_definition(document: str) -> None:
    from jsonschema import Draft202012Validator
    Draft202012Validator.check_schema(json.loads(document))
