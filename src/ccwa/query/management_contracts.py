# feature_ids: REC-07, REC-08, TOOL-03, APP-02, NFR-07
"""Controlled storage and prompt-snapshot operations, shared by UI and help."""
from ccwa.core.schema import object_schema
from ccwa.query.registry import OperationSpec
from ccwa.query.job_contracts import job_schema

UUID = {"type": "string", "format": "uuid"}
TEXT = {"type": "string"}
COUNT = {"type": "integer", "minimum": 0}
UPLOAD_HEADERS = {"content_range": "Content-Range", "chunk_sha256": "X-Chunk-SHA256",
                  "upload_id": "X-Upload-ID", "filename": "X-Filename"}
IDS = {"type": "array", "minItems": 1, "maxItems": 1000, "uniqueItems": True, "items": UUID}
METADATA = {"name": {"type": "string", "minLength": 1, "maxLength": 256},
    "note": {"type": "string", "maxLength": 65536},
    "tags": {"type": "array", "maxItems": 64, "uniqueItems": True, "items": {"type": "string", "minLength": 1, "maxLength": 128}}}


def snapshot_schema():
    section = object_schema({"section_id": TEXT, "part_id": TEXT, "field": TEXT, "kind": TEXT,
        "source_refs": {"type": "array", "items": {"type": "object"}}, "content_hash": TEXT,
        "utf8_bytes": COUNT, "unicode_chars": COUNT})
    return object_schema({"prompt_snapshot_id": UUID, **METADATA, "revision": COUNT, "created_at": COUNT,
        "source_step_id": {"type": ["string", "null"]}, "source_ref": {"type": ["object", "null"]},
        "sections": {"type": "array", "items": section}, "content_hashes": {"type": "array", "items": TEXT},
        "normalization_version": TEXT, "provenance": {"type": "object"}})


def annotation_impact_schema():
    return object_schema({"stars": COUNT, "step_notes": COUNT,
                          "thread_notes": {"type": ["integer", "null"], "minimum": 0}})


def preview_schema(*, recordings=False):
    # Storage and snapshot deletion share identity/version checks; each domain
    # supplies object metadata appropriate to its preview.
    impact = {"annotation_impact": annotation_impact_schema()} if recordings else {}
    return object_schema({"preview_id": UUID, "preview_token": UUID, **impact,
        "object_ids": {"type": "array", "items": {"type": ["string", "object"]}},
        "source_id": {"type": ["string", "null"]}, "catalog_revision": COUNT,
        "count": COUNT, "bytes": COUNT, "expires_at": COUNT,
        "revisions": {"type": "object"}, "kind": TEXT},
        ["preview_token", "object_ids", "count", "expires_at", *impact])


def register_management(registry, handler, *, rebuild_enabled=False):
    empty = object_schema({}, [])
    annotation = object_schema({"annotation_id": UUID, "target_step_id": TEXT, "star": {"type": "boolean"},
        "note": TEXT, "revision": COUNT, "updated_at": {"type": ["integer", "null"]}})
    registry.register(OperationSpec("ui.annotation.get", "GET", "/api/ui/steps/{id}/annotation",
        "Read the current annotation before a revision-bound edit.", ("TOOL-03", "APP-02"), (),
        empty, annotation, audience="ui", capability="ui", formats=("json",)),
        lambda arguments: handler("ui.annotation.get", arguments))
    selection = {"source_id": UUID, "dates": {"type": "array", "items": {"type": "string", "format": "date"},
        "minItems": 1, "maxItems": 1000, "uniqueItems": True}}
    token = {"preview_token": UUID}
    specs = [
        ("ui.annotation.save", "/api/ui/steps/{id}/annotation", {"expected_revision": COUNT, "star": {"type": "boolean"},
            "note": {"type": "string", "maxLength": 65536}}, annotation),
        ("ui.snapshots.create", "/api/ui/snapshots", {"step_id": TEXT, "parts": {"type": "array", "minItems": 1,
            "maxItems": 1000, "uniqueItems": True, "items": object_schema({"part_id": TEXT, "field": TEXT})}, **METADATA}, snapshot_schema()),
        ("ui.snapshots.update", "/api/ui/snapshots/{id}/update", {"expected_revision": COUNT, **METADATA}, snapshot_schema()),
        ("ui.snapshots.export", "/api/ui/snapshots/export", {"ids": IDS}, job_schema()),
        ("ui.snapshots.import.preview", "/api/ui/snapshots/import-preview", {"upload_id": UUID}, job_schema()),
        ("ui.snapshots.import", "/api/ui/snapshots/import", token, job_schema()),
        ("ui.snapshots.delete.preview", "/api/ui/snapshots/delete-preview", {"ids": IDS}, preview_schema()),
        ("ui.snapshots.delete", "/api/ui/snapshots/delete", token, job_schema()),
        ("ui.storage.export", "/api/ui/storage/export", selection, job_schema()),
        ("ui.storage.import.preview", "/api/ui/storage/import-preview", {"upload_id": UUID}, job_schema()),
        ("ui.storage.import", "/api/ui/storage/import", token, job_schema()),
        ("ui.storage.delete.preview", "/api/ui/storage/delete-preview", selection, preview_schema(recordings=True)),
        ("ui.storage.delete", "/api/ui/storage/delete", token, job_schema()),
    ]
    if rebuild_enabled:
        specs.append(("ui.storage.rebuild", "/api/ui/storage/rebuild", selection, job_schema()))
    for operation, path, fields, output in specs:
        input_schema = object_schema(fields)
        if operation == "ui.annotation.save":
            input_schema = object_schema(fields, ["expected_revision"]) | {"minProperties": 2}
        registry.register(OperationSpec(operation, "POST", path, "Apply a validated, revision-bound " + operation + ".",
            ("REC-07", "TOOL-03", "NFR-07"), (), empty, output, audience="ui", capability="ui",
            formats=("json",), effect="write", idempotency="required", input_schema=input_schema),
            lambda arguments, op=operation: handler(op, arguments))
    upload = object_schema({"upload_id": UUID, "filename": TEXT, "size": COUNT, "received_bytes": COUNT,
        "sha256": {"type": ["string", "null"]}, "state": {"enum": ["partial", "ready"]}, "expires_at": COUNT})
    registry.register(OperationSpec("ui.upload", "POST", "/api/ui/uploads",
        "Upload application/octet-stream, Content-Range and X-Chunk-SHA256; each segment needs a UUID Idempotency-Key. Optional X-Upload-ID resumes a transfer; initial ID equals the first key.",
        ("REC-07", "NFR-07"), (), empty, upload, audience="ui", capability="ui", formats=("json",),
        effect="write", idempotency="required", request_media_type="application/octet-stream", input_headers=UPLOAD_HEADERS,
        input_schema=object_schema({
            "content_range": TEXT, "chunk_sha256": TEXT, "upload_id": UUID,
            "filename": {"type": "string", "maxLength": 256, "x-header-encoding": "percent-encoded-utf8"}},
            ["content_range", "chunk_sha256"])),
        lambda arguments: handler("ui.upload", arguments))
    registry.register(OperationSpec("ui.downloads.get", "GET", "/api/ui/downloads/{id}",
        "Download the controlled immutable export bytes. HTTP supports Range and ETag.",
        ("REC-07", "TOOL-03"), (), empty, {"type": "string", "contentEncoding": "binary"}, audience="ui", capability="ui", formats=("json",)),
        lambda arguments: handler("ui.downloads.get", arguments))
