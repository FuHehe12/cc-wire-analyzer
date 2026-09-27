# feature_ids: APP-04
"""Deterministic examples from the same input schemas as validation."""
import json
import hashlib


def sample(schema):
    if "const" in schema:
        return schema["const"]
    if "default" in schema:
        return schema["default"]
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        keys = list(schema.get("required", ()))
        keys += [key for key in schema.get("properties", {}) if key not in keys][:max(0, schema.get("minProperties", 0)-len(keys))]
        return {key: sample(schema["properties"][key]) for key in keys}
    if kind == "array":
        return [sample(schema["items"]) for _ in range(schema.get("minItems", 0))]
    if kind == "integer":
        return schema.get("minimum", 0)
    if kind == "boolean":
        return False
    if schema.get("format") == "uuid":
        return "00000000-0000-4000-8000-000000000001"
    return "example"


def operation_example(spec):
    if spec.method == "GET":
        formatted = "format" in spec.params_schema.get("properties", {})
        return {"http": f"GET {spec.path}" + ("?format=json" if formatted else ""),
                "cli": f"python src/main.py query {spec.operation_id}" + (" --param format=json" if formatted else "") if spec.audience == "shared" else None}
    body = sample(spec.input_schema)
    key = "00000000-0000-4000-8000-000000000002"
    if spec.request_media_type == "application/octet-stream":
        metadata = {"content_range": "bytes 0-6/7", "chunk_sha256": hashlib.sha256(b"example").hexdigest()}
        return {"http": f"POST {spec.path}", "headers": {"Content-Type": spec.request_media_type, "Idempotency-Key": key,
            **{spec.input_headers[name]: value for name, value in metadata.items()}}, "body": "example", "cli": None}
    return {"http": f"POST {spec.path}", "headers": {"Content-Type": "application/json", "Idempotency-Key": key}, "body": body,
            "cli": f"python src/main.py invoke {spec.operation_id} --idempotency-key {key} --json '{json.dumps(body)}'"
            if spec.audience == "shared" else None}
