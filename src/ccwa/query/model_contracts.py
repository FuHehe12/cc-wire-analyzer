# feature_ids: TOOL-02, TOOL-06, NFR-07
"""Registered UI-only external model actions and their controlled result readers."""
from ccwa.core.schema import object_schema
from ccwa.query.job_contracts import job_schema
from ccwa.query.registry import OperationSpec
from ccwa.query.settings_contracts import model_schema

TEXT = {"type": "string"}
COUNT = {"type": "integer", "minimum": 0}
UUID = {"type": "string", "format": "uuid"}
HASH = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
CHUNK = {"type": "integer", "minimum": 500, "maximum": 16000}


def part_reference():
    fields = {"step_id": TEXT, "prompt_snapshot_id": UUID, "part_id": TEXT, "field": TEXT, "parser_version": TEXT,
        "offset_chars": COUNT, "length_chars": {"type": "integer", "minimum": 1}, "text_sha256": HASH}
    return object_schema(fields, ["part_id", "text_sha256"]) | {"oneOf": [
        {"required": ["step_id"], "not": {"required": ["prompt_snapshot_id"]}},
        {"required": ["prompt_snapshot_id"], "not": {"required": ["step_id"]}}]}


def register_models(registry, handler, read_handler):
    draft = model_schema(changes=True)["properties"]
    draft = object_schema({key: value for key, value in draft.items() if key not in {"profile_id", "name", "concurrency"}}, [])
    base = {"profile_id": UUID, "part_ref": part_reference(), "chunk_chars": CHUNK}
    rows = [
        ("ui.model.test", "/api/ui/model/test", object_schema({"profile_id": UUID, "draft_override": draft}, ["profile_id"])),
        ("ui.translate", "/api/ui/translations", object_schema(base | {"target_language": {"enum": ["zh", "en", "ja"]}}, ["profile_id", "part_ref", "target_language"])),
        ("ui.explain", "/api/ui/explanations", object_schema(base | {"prompt_profile": {"enum": ["plain", "technical"]}}, ["profile_id", "part_ref", "prompt_profile"]))]
    for operation, path, schema in rows:
        registry.register(OperationSpec(operation, "POST", path, "Explicitly send selected text to the saved model as a cancellable job.",
            ("TOOL-02", "TOOL-06", "NFR-07"), (), object_schema({}, []), job_schema(), audience="ui", capability="ui",
            formats=("json",), effect="write", idempotency="required", input_schema=schema),
            lambda arguments, op=operation: handler(op, arguments))
    result = object_schema({"source_hash": HASH, "selection_hash": HASH, "mode": {"enum": ["test", "translate", "explain"]},
        "target_language": {"type": ["string", "null"]}, "model": TEXT, "profile_id": UUID, "model_fingerprint": HASH,
        "prompt_version": TEXT, "source_ref": {"type": "object"}, "total_chars": COUNT, "job_id": UUID, "revision": COUNT,
        "completeness": {"enum": ["complete", "incomplete"]}})
    segment = object_schema({"part_no": COUNT, "parent_no": {"type": ["integer", "null"]}, "start": COUNT, "end": COUNT,
        "state": {"enum": ["queued", "split", "succeeded", "failed"]}, "input_hash": HASH,
        "output_hash": {"type": ["string", "null"]}, "usage": {"type": "object"}, "error": {"type": ["object", "null"]},
        "read_link": {"type": ["string", "null"]}})
    schemas = [("ui.model.results", "/api/ui/model/results/{id}", object_schema({"cursor": TEXT,
        "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        "max_bytes": {"type": "integer", "minimum": 1024, "maximum": 1048576}}, []),
        object_schema({"result": result, "segments": {"type": "array", "items": segment}, "snapshot_id": UUID,
            "next": {"type": ["string", "null"]}, "truncated": {"type": "boolean"}})),
        ("ui.model.result.part", "/api/ui/model/results/{id}/parts/{part}", object_schema({"sha256": HASH,
            "offset_chars": COUNT, "length_chars": {"type": "integer", "minimum": 1, "maximum": 65536}}, ["sha256"]),
            object_schema({"text": TEXT, "offset_chars": COUNT, "length_chars": COUNT, "total_chars": COUNT,
                "sha256": HASH, "next_offset_chars": {"type": ["integer", "null"]}}))]
    for operation, path, schema, output in schemas:
        registry.register(OperationSpec(operation, "GET", path, "Read model results, including incomplete segments, without further model calls.",
            ("TOOL-02", "TOOL-06"), (), schema, output, audience="ui", capability="ui", formats=("json",)),
            lambda arguments, op=operation: read_handler(op, arguments))
