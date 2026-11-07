# feature_ids: SEQ-01, SEQ-02, SEQ-03, SEQ-04, APP-04
"""Thread discovery uses the same public scope and frozen-page envelope."""
from ccwa.core.schema import object_schema
from ccwa.query.job_contracts import job_schema
from ccwa.query.read_contracts import parameters, page_schema, TEXT, NULLTEXT, COUNT
from ccwa.query.registry import OperationSpec

ROUTES = {"threads.list": "/api/threads", "threads.resolve": "/api/threads/resolve",
          "threads.get": "/api/threads/{id}", "threads.tree": "/api/threads/{id}/tree"}
TEXTS = {"type": "array", "items": TEXT}
OBJECTS = {"type": "array", "items": {"type": "object"}}
STAMP = {"type": ["integer", "null"], "minimum": 0}


def annotation_schema():
    return object_schema({"thread_id": TEXT, "source_id": NULLTEXT, "title": TEXT,
        "tags": TEXTS, "note": TEXT, "revision": COUNT, "updated_at": STAMP})


def thread_schema():
    return object_schema({"thread_id": TEXT, "source_id": TEXT, "client": TEXT,
        "identity_state": {"enum": ["reported", "session_scope", "unresolved"]},
        "native_refs": OBJECTS, "native_refs_total": COUNT, "native_refs_truncated": {"type": "boolean"},
        "parent_thread_ids": TEXTS, "parent_thread_count": COUNT,
        "parent_thread_ids_truncated": {"type": "boolean"}, "identity_reasons": TEXTS,
        "first_seen_at": TEXT, "last_seen_at": TEXT, "first_step_id": TEXT, "step_count": COUNT,
        "tool_count": COUNT, "error_count": COUNT, "input_preview": NULLTEXT,
        "preview_step_id": NULLTEXT, "last_input_preview": NULLTEXT,
        "title": TEXT, "tags": TEXTS, "annotation_revision": COUNT,
        "annotation_updated_at": STAMP, "links": {"type": "object"},
        "related": OBJECTS,
        "coverage": object_schema({"unresolved_steps": COUNT, "relation_count": COUNT})})


def register_threads(registry, handler):
    summary = thread_schema()
    directory = object_schema({"items": {"type": "array", "items": summary},
        "total_items": COUNT, "unresolved_step_count": COUNT})
    resolution = object_schema({"status": {"enum": ["not_found", "unique", "ambiguous"]},
        "resolution_complete": {"type": "boolean"},
        "candidates": {"type": "array", "items": summary}, "candidate_count": COUNT,
        "matched_by": TEXTS, "unresolved_step_count": COUNT})
    tree = object_schema({"root_thread_id": TEXT, "items": OBJECTS,
        "total_items": COUNT, "includes_descendants": {"const": True},
        "recorded_only": {"const": True}})
    extras = {"q": {"type": "string", "minLength": 1, "maxLength": 256,
                     "description": "Case-insensitive thread title, tag or visible input search."},
              "tag": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 128},
                      "minItems": 1, "maxItems": 32, "uniqueItems": True}}
    selectors = {"step_id": TEXT, "native_actor_id": TEXT, "native_scope": TEXT}
    rows = [
        ("threads.list", ("Q-03", "Q-17"), extras, directory,
         "Find threads by title, tags, native session or launch."),
        ("threads.resolve", ("Q-03", "Q-10"), selectors, resolution,
         "Resolve step, launch or native identity to thread candidates."),
        ("threads.get", ("Q-04", "Q-10"), {}, {"oneOf": [
            object_schema({"thread": summary, "annotation": annotation_schema(), "identity_resolution": {"type": "object"}}),
            object_schema({"thread": {"type": "null"}, "annotation": annotation_schema(),
                           "identity_resolution": {"type": "object"}})]},
         "Read a thread, its labels and frozen analysis links."),
        ("threads.tree", ("Q-10",), {}, tree,
         "Page a thread and its evidenced descendants and relationships.")]
    for operation, questions, extra, output, description in rows:
        registry.register(OperationSpec(operation, "GET", ROUTES[operation], description,
            ("SEQ-01", "SEQ-02", "SEQ-03", "SEQ-04", "APP-04"), questions,
            parameters(extra=extra), page_schema({"oneOf": [output, object_schema({"job": job_schema()})]}),
            item_limit=20, byte_budget=32768), lambda arguments, op=operation: handler(op, arguments))
    registry.register(OperationSpec("threads.annotate", "POST", "/api/threads/{id}/annotation",
        "Save thread title, tags and note with revision checks.",
        ("SEQ-01", "APP-04"), (), object_schema({}, []), annotation_schema(),
        input_schema=object_schema({"expected_revision": COUNT,
            "title": {"type": "string", "maxLength": 256},
            "tags": {"type": "array", "maxItems": 32, "uniqueItems": True,
                "items": {"type": "string", "minLength": 1, "maxLength": 64}},
            "note": {"type": "string", "maxLength": 65536}}, ["expected_revision"]),
        formats=("json",), effect="write", idempotency="required", byte_budget=1048576),
        lambda arguments: handler("threads.annotate", arguments))
