# feature_ids: APP-04, NFR-08
"""Generate JSON Schema and JSDoc from operation schemas, not a second table."""
from __future__ import annotations

from typing import Any

from ccwa.core.schema import dumps


def js_type(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "const" in schema:
        return dumps(schema["const"])
    if "enum" in schema:
        return "(" + "|".join(dumps(value) for value in schema["enum"]) + ")"
    if "anyOf" in schema or "oneOf" in schema:
        return "(" + "|".join(js_type(part) for part in schema.get("anyOf", schema.get("oneOf", []))) + ")"
    kind = schema.get("type")
    if isinstance(kind, list):
        return "(" + "|".join(js_type({**schema, "type": value}) for value in kind) + ")"
    if kind == "array":
        return "Array<" + js_type(schema.get("items", {})) + ">"
    if kind == "object":
        properties = schema.get("properties")
        if not properties:
            return "Object<string, *>"
        required = schema.get("required", [])
        return "{" + ", ".join(
            f'{dumps(name)}: {js_type(value)}' + ("" if name in required else "|undefined")
            for name, value in properties.items()) + "}"
    return {"integer": "number", "number": "number", "string": "string",
            "boolean": "boolean", "null": "null"}.get(kind, "*")


def jsdoc_from_schema(document: dict[str, Any]) -> str:
    lines = ["// Generated from CCWA operation schemas; do not edit."]
    for name, definition in document["$defs"].items():
        # Escaping prevents descriptions/enum values from terminating a comment.
        type_text = js_type(definition).replace("*/", "*\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        lines.append("/** @typedef {" + type_text + "} " + name + " */")
    return "\n".join(lines) + "\n"
