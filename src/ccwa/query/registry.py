# feature_ids: APP-03, APP-04, APP-05, NFR-07, NFR-08
"""Only implemented operations are registered; handlers are injected explicitly."""
from __future__ import annotations

import re
import inspect
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ccwa.core.errors import AppError, action_catalog, bad_parameter, error_catalog
from ccwa.core.schema import check_schema, freeze_json, json_value, object_schema, public_definitions, validate_json
from ccwa.core.scope import QueryInput, query_values
from ccwa.query.export import jsdoc_from_schema
from ccwa.query.render import render
from ccwa.query.examples import operation_example

Handler = Callable[[Mapping[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class OperationSpec:
    operation_id: str
    method: str
    path: str
    summary: str
    feature_ids: tuple[str, ...]
    question_ids: tuple[str, ...]
    params_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any]
    audience: str = "shared"
    input_schema: Mapping[str, Any] | None = None
    default_view: str = "outline"
    item_limit: int = 50
    byte_budget: int = 65536
    formats: tuple[str, ...] = ("json", "markdown", "html")
    effect: str = "read"
    capability: str | None = None
    timeout_ms: int = 5000
    idempotency: str = "none"
    request_media_type: str | None = None
    input_headers: Mapping[str, str] | None = None

    def __post_init__(self) -> None:
        for name in ("feature_ids", "question_ids", "formats"):
            values = getattr(self, name)
            if isinstance(values, str) or not all(isinstance(value, str) for value in values):
                raise ValueError("Operation metadata must use string sequences")
            object.__setattr__(self, name, tuple(values))
        if not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+", self.operation_id):
            raise ValueError("Invalid operation identifier")
        if self.method not in ("GET", "POST") or not self.path.startswith("/api/"):
            raise ValueError("Invalid public method or path")
        if any(c in self.path for c in "?#\\\r\n") or ".." in self.path:
            raise ValueError("Invalid public route")
        if not self.feature_ids or self.audience not in ("shared", "ui"):
            raise ValueError("Operation requires features and a known audience")
        if any(re.fullmatch(r"[A-Z]+-[0-9]{2}", value) is None for value in self.feature_ids):
            raise ValueError("Invalid feature identifier")
        if any(re.fullmatch(r"Q-[0-9]{2}", value) is None for value in self.question_ids):
            raise ValueError("Invalid question identifier")
        if self.audience == "shared" and self.method == "GET" and not self.question_ids:
            raise ValueError("Shared reads require question identifiers")
        if self.method == "GET" and (self.effect != "read" or self.input_schema is not None):
            raise ValueError("GET cannot have write effects or a request body")
        media = self.request_media_type or ("application/json" if self.method == "POST" else None)
        if media not in (None, "application/json", "application/octet-stream"):
            raise ValueError("Unsupported request media type")
        if self.method == "GET" and media is not None:
            raise ValueError("GET cannot declare a request media type")
        headers = dict(self.input_headers or {})
        if headers and media != "application/octet-stream":
            raise ValueError("Input header mapping requires a binary request")
        if any(key not in (self.input_schema or {}).get("properties", {}) or
               not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", value) for key, value in headers.items()):
            raise ValueError("Invalid input header mapping")
        if len({value.lower() for value in headers.values()}) != len(headers):
            raise ValueError("Duplicate input header mapping")
        object.__setattr__(self, "request_media_type", media)
        object.__setattr__(self, "input_headers", freeze_json(headers))
        if not self.formats or set(self.formats) - {"json", "markdown", "html"}:
            raise ValueError("Invalid operation formats")
        if (type(self.item_limit) is not int or not 1 <= self.item_limit <= 500
                or type(self.byte_budget) is not int or not 1 <= self.byte_budget <= 1048576
                or type(self.timeout_ms) is not int or self.timeout_ms <= 0):
            raise ValueError("Invalid operation budget")
        for schema in (self.params_schema, self.output_schema, self.input_schema):
            if schema is not None:
                check_schema(json_value(schema))
        if self.params_schema.get("type") != "object" or self.params_schema.get("additionalProperties") is not False:
            raise ValueError("Parameter schema must explicitly reject unknown fields")
        format_schema = self.params_schema.get("properties", {}).get("format")
        if format_schema is not None and set(format_schema.get("enum", ())) != set(self.formats):
            raise ValueError("Format metadata must match its parameter schema")
        for name in ("params_schema", "output_schema", "input_schema"):
            object.__setattr__(self, name, freeze_json(getattr(self, name)))

    def to_dict(self) -> dict[str, Any]:
        return {"operation_id": self.operation_id, "method": self.method, "path": self.path,
                "summary": self.summary, "audience": self.audience,
                "feature_ids": list(self.feature_ids), "question_ids": list(self.question_ids),
                "params_schema": json_value(self.params_schema),
                "input_schema": json_value(self.input_schema),
                "output_schema": json_value(self.output_schema),
                "default_view": self.default_view, "item_limit": self.item_limit,
                "byte_budget": self.byte_budget, "formats": list(self.formats),
                "effect": self.effect, "capability": self.capability,
                "timeout_ms": self.timeout_ms, "idempotency": self.idempotency,
                "request_media_type": self.request_media_type, "input_headers": json_value(self.input_headers),
                "examples": [operation_example(self)]}


class Registry:
    def __init__(self) -> None:
        self._specs: dict[str, OperationSpec] = {}
        self._handlers: dict[str, Handler] = {}
        self._routes: dict[tuple[str, str], str] = {}

    def register(self, spec: OperationSpec, handler: Handler) -> None:
        if spec.operation_id in self._specs or (spec.method, spec.path) in self._routes:
            raise ValueError("Duplicate operation identifier or route")
        if not callable(handler):
            raise TypeError("An implemented handler is required")
        self._specs[spec.operation_id] = spec
        self._handlers[spec.operation_id] = handler
        self._routes[spec.method, spec.path] = spec.operation_id

    def specs(self) -> tuple[OperationSpec, ...]:
        return tuple(self._specs.values())

    def get(self, operation_id: str) -> OperationSpec:
        try:
            return self._specs[operation_id]
        except (KeyError, TypeError):
            raise AppError("unknown_operation") from None

    def by_route(self, method: str, path: str) -> OperationSpec:
        operation_id = self._routes.get((method, path))
        if operation_id is None:
            for (verb, template), candidate in self._routes.items():
                pattern = re.sub(r"\\\{[a-z_]+\\\}", r"[^/]+", re.escape(template))
                if verb == method and re.fullmatch(pattern, path):
                    operation_id = candidate
                    break
        if operation_id is None:
            raise AppError("unknown_operation")
        return self._specs[operation_id]

    def validate_params(self, operation_id: str, params: QueryInput) -> dict[str, Any]:
        spec = self.get(operation_id)
        raw = query_values(params)
        props = spec.params_schema.get("properties", {})
        normalized: dict[str, Any] = {}
        for name, values in raw.items():
            if name not in props:
                raise bad_parameter(name, "unsupported_parameter")
            if props[name].get("type") == "array":
                normalized[name] = values
            elif len(values) == 1:
                value = values[0]
                if props[name].get("type") == "integer" and isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value):
                    value = int(value)
                elif props[name].get("type") == "boolean" and value in ("true", "false"):
                    value = value == "true"
                normalized[name] = value
            else:
                raise bad_parameter(name, "duplicate_parameter")
        for name, prop in props.items():
            if name not in normalized and "default" in prop:
                normalized[name] = json_value(prop["default"])
        try:
            validate_json(json_value(spec.params_schema), normalized)
        except Exception as exc:
            # Validation errors expose their input in str(exc), so never return it.
            from jsonschema import ValidationError
            if not isinstance(exc, ValidationError):
                raise
            field_name = str(next(iter(exc.absolute_path), "parameters"))
            raise bad_parameter(field_name, "schema_validation_failed") from None
        return normalized

    def execute(self, operation_id: str, params: QueryInput = ()) -> dict[str, Any]:
        arguments = self.validate_params(operation_id, params)
        spec = self.get(operation_id)
        result = self._handlers[operation_id](arguments)
        try:
            data = json_value(result)
            validate_json(json_value(spec.output_schema), data)
        except (TypeError, ValueError):
            raise AppError("internal", details={"operation_id": operation_id, "reason": "invalid_output"}) from None
        except Exception as exc:
            from jsonschema import ValidationError
            if not isinstance(exc, ValidationError):
                raise
            raise AppError("internal", details={"operation_id": operation_id, "reason": "invalid_output"}) from None
        return data

    def validate_body(self, operation_id: str, body: dict) -> dict:
        spec = self.get(operation_id)
        if spec.input_schema is None:
            raise bad_parameter("body", "operation_has_no_input")
        try:
            validate_json(json_value(spec.input_schema), body)
        except Exception as exc:
            from jsonschema import ValidationError
            if not isinstance(exc, ValidationError):
                raise
            raise bad_parameter(str(next(iter(exc.absolute_path), "body")), "schema_validation_failed") from None
        return body

    async def execute_call(self, operation_id: str, params=(), *, body=None, context=None):
        arguments = self.validate_params(operation_id, params)
        if body is not None:
            arguments["_body"] = self.validate_body(operation_id, body)
        arguments["_context"] = context or {}
        result = self._handlers[operation_id](arguments)
        if inspect.isawaitable(result):
            result = await result
        data = json_value(result)
        try:
            validate_json(json_value(self.get(operation_id).output_schema), data)
        except Exception as exc:
            from jsonschema import ValidationError
            if not isinstance(exc, (ValidationError, TypeError, ValueError)):
                raise
            raise AppError("internal", details={"operation_id": operation_id, "reason": "invalid_output"}) from None
        return data

    def help(self, topic: str | None = None) -> dict[str, Any]:
        if topic is None:
            return {"schema_version": 1, "operations": [
                {"operation_id": spec.operation_id, "method": spec.method, "path": spec.path,
                 "question_ids": list(spec.question_ids), "summary": spec.summary}
                for spec in self.specs() if spec.audience == "shared"], "errors": [], "actions": [],
                "usage": "Read the index first; GET /api/ai-guide?topic=<operation_id> for exact parameters, result schema and errors. CLI: help <operation_id> --json; query <operation_id> --param KEY=VALUE. Reads default to recent data; use explicit source/since/until for history. Follow next.page and next.parts unchanged; coverage and null values report missing evidence. Long queries return a job: poll jobs.get, then follow result_ref. Writes require a UUID Idempotency-Key. UI operations require the desktop capability and are omitted from this index."}
        # UI bootstrap explicitly asks for the full catalog. This exposes only
        # schemas, never control tokens; ordinary Agent help stays bounded.
        selected = self.specs() if topic == "contracts" else (self.get(topic),)
        return {"schema_version": 1, "operations": [spec.to_dict() for spec in selected],
                "errors": error_catalog(), "actions": action_catalog(),
                "usage": "query <operation_id> --param KEY=VALUE; local help: python src/main.py help runtime.get --json; only listed operations are available"}

    def export_schema(self) -> dict[str, Any]:
        definitions = public_definitions()
        operations = []
        for spec in self.specs():
            name = "".join(part[:1].upper() + part[1:] for part in spec.operation_id.split("."))
            definitions[name + "Params"] = json_value(spec.params_schema)
            definitions[name + "Result"] = json_value(spec.output_schema)
            if spec.input_schema is not None:
                definitions[name + "Input"] = json_value(spec.input_schema)
            operations.append({"operation_id": spec.operation_id, "method": spec.method,
                               "path": spec.path,
                               "request_media_type": spec.request_media_type,
                               "input_headers": json_value(spec.input_headers),
                               "params": {"$ref": "#/$defs/" + name + "Params"},
                               "result": {"$ref": "#/$defs/" + name + "Result"},
                               "input": {"$ref": "#/$defs/" + name + "Input"} if spec.input_schema is not None else None})
        return {"$schema": "https://json-schema.org/draft/2020-12/schema",
                "$id": "urn:ccwa:api:a0", "$defs": definitions,
                "x-ccwa-operations": operations}

    def export_jsdoc(self) -> str:
        return jsdoc_from_schema(self.export_schema())

    @staticmethod
    def render(data: Any, format_name: str = "json") -> str:
        return render(data, format_name)


def build_registry(runtime_handler: Callable[[], dict[str, Any]], *,
                   runtime_schema: dict[str, Any] | None = None) -> Registry:
    if runtime_schema is None:
        raise ValueError("The app must supply the current runtime DTO schema")
    registry = Registry()
    formats = {"enum": ["json", "markdown", "html"], "default": "json"}
    registry.register(OperationSpec(
        "runtime.get", "GET", "/api/runtime", "Read this service instance's identity and current runtime state.",
        ("APP-03", "REC-09"), ("Q-01", "Q-02"),
        object_schema({"format": formats}, []), runtime_schema),
        lambda params: runtime_handler())
    guide_schema = object_schema({"schema_version": {"const": 1},
                                  "operations": {"type": "array", "items": {"type": "object"}},
                                  "errors": {"type": "array", "items": {"type": "object"}},
                                  "actions": {"type": "array", "items": {"type": "object"}},
                                  "usage": {"type": "string"}})
    registry.register(OperationSpec(
        "guide.read", "GET", "/api/ai-guide", "Read help and schemas for implemented operations.",
        ("APP-04",), ("Q-01",), object_schema({
            "format": formats, "topic": {"type": "string", "minLength": 1, "maxLength": 128}}, []), guide_schema),
        lambda params: registry.help(params.get("topic")))
    return registry
