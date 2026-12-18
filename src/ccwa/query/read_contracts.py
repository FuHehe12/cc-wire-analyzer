# feature_ids: APP-04, APP-05, PRO-05, SEQ-05, REC-04
"""Public schemas for bounded frozen reads, generated for every adapter."""
from ccwa.core.schema import object_schema, public_definitions
from ccwa.query.registry import OperationSpec

TEXT = {"type": "string"}
NULLTEXT = {"type": ["string", "null"]}
COUNT = {"type": "integer", "minimum": 0}
NULLNUMBER = {"type": ["number", "null"]}


def parameters(*, extra=None):
    props = dict(public_definitions()["Scope"]["properties"])
    props.pop("time_mode")
    # Null is an internal normalized value, never a query-string value.
    for name in ("since", "until", "session", "exclude_session", "client_session_id", "thread_id", "launch_id", "line_id", "tool"):
        props[name] = TEXT
    props["session"] = TEXT | {"description": "Include a CCWA session_id from sessions.list (e.g. session=session_...)."}
    props["exclude_session"] = TEXT | {"description": "Exclude a CCWA session_id (e.g. exclude_session=session_...)."}
    props["client_session_id"] = TEXT | {"description": "Match a native ID reported by the client. A CCWA session_id goes in session."}
    props["thread_id"] = TEXT | {"description": "Stable CCWA conversation thread. All analysis operations use this same scope."}
    props["include_descendants"] = {"type": "boolean", "description": "Include evidenced descendant threads; requires thread_id. Default false. Missing relationships remain unknown."}
    props["star"] = {"type": "boolean"}
    for name in ("client", "protocol", "provider", "model", "kind", "status"):
        props[name] = dict(props[name], minItems=1)
    props.update({"limit": {"type": "integer", "minimum": 1, "maximum": 500},
        "max_bytes": {"type": "integer", "minimum": 1, "maximum": 1048576},
        "view": {"enum": ["summary", "outline", "full"]},
        "format": {"enum": ["json", "markdown", "html"]}, "cursor": TEXT, "snapshot_id": TEXT})
    props.update(extra or {})
    return object_schema(props, [])


def page_schema(data):
    coverage = object_schema({"selected": {"type": ["integer", "null"], "minimum": 0},
        **{name: COUNT for name in ("scanned", "parsed", "partial", "unavailable", "pending")},
        "complete": {"type": "boolean"}, "reasons": {"type": "array", "items": TEXT}})
    return object_schema({"data": data, "coverage": coverage, "truncated": {"type": "boolean"},
        "next": object_schema({"page": NULLTEXT, "parts": {"type": "array", "items": TEXT}}),
        "as_of": {"type": "string", "format": "date-time"}, "snapshot_id": TEXT})


def summary_schema():
    changes = object_schema({"state": {"enum": ["unknown", "same", "changed"]},
        "changed_names": {"type": "array", "items": TEXT}, "compared_step_id": NULLTEXT})
    return object_schema({"fields": {"const": "summary"}, "step_id": public_definitions()["StepId"],
        "ingest_seq": COUNT, "source_id": {"type": "string", "format": "uuid"},
        "started_at": {"type": "string", "format": "date-time"},
        "fidelity": {"enum": ["exact", "reconstructed"]}, "limitations": {"type": "array", "items": TEXT},
        **{name: TEXT for name in ("capture_state", "parse_state", "status", "membership", "kind", "upstream")},
        **{name: NULLTEXT for name in ("client_session_id", "session_id", "turn_id", "actor_id", "thread_id", "thread_identity_state", "launch_id", "line_id", "client", "protocol", "provider", "model", "preview")},
        "duration": NULLNUMBER, "usage": object_schema({name: {"type": ["integer", "null"], "minimum": 0}
            for name in ("input", "input_total", "output", "cache_read", "cache_write", "reasoning")}),
        "changes": object_schema({"parameters": changes}),
        "annotation": object_schema({"star": {"type": "boolean"}, "revision": COUNT})})


def descriptor_schema():
    return object_schema({**{name: TEXT for name in ("part_id", "field", "kind", "title_key", "completeness", "read_link")},
        "utf8_bytes": COUNT, "unicode_chars": {"type": ["integer", "null"], "minimum": 0},
        **{name: NULLTEXT for name in ("container_id", "role", "parameter_path", "name", "preview")},
        "direction": {"enum": ["request", "response", None]},
        **{name: {"type": ["integer", "null"], "minimum": 0} for name in ("message_index", "candidate_index", "ordinal")},
        "group": {"enum": ["instructions", "request", "response", "parameters", "tools", "metadata"]},
        "is_new_input": {"type": "boolean"},
        "visibility": {"enum": ["plain", "summary", "encrypted", "redacted", "signature", None]},
        "parameter_known": {"type": ["boolean", "null"]}, "explanation_key": NULLTEXT,
        "source_refs": {"type": "array", "items": {"type": "object"}},
        "source_refs_total": COUNT, "source_refs_truncated": {"type": "boolean"}})


def register_reads(registry, handler):
    from ccwa.query.special_projection import special_schema
    from ccwa.query.timeline_contracts import timing_schema, changes_table_schema
    from ccwa.query.job_contracts import job_schema
    parts = {"type": "array", "items": descriptor_schema()}
    outline = object_schema({"step": summary_schema(), "parts": parts,
        "special": special_schema(),
        "pending": {"type": "boolean"}, "raw_links": object_schema({"request": TEXT, "response": TEXT})})
    rows = [
        ("steps.list", "/api/steps", "Use session=session_...&fields=timing or fields=changes.", ("Q-02", "Q-08", "Q-09"),
         {"fields": {"enum": ["summary", "timing", "changes"]}}, {"oneOf": [
             object_schema({"items": {"type": "array", "items": summary_schema()}}),
             timing_schema(), changes_table_schema(), object_schema({"job": job_schema()})]}),
        ("steps.get", "/api/steps/{id}", "Read a step outline and its content references.", ("Q-05",), {}, outline),
        ("steps.request", "/api/steps/{id}/request", "Read request content references.", ("Q-05",), {},
         object_schema({"step_id": TEXT, "direction": {"const": "request"}, "parts": parts})),
        ("steps.response", "/api/steps/{id}/response", "Read response content references.", ("Q-05",), {},
         object_schema({"step_id": TEXT, "direction": {"const": "response"}, "parts": parts})),
        ("steps.part", "/api/steps/{id}/parts/{part}", "Read one Unicode content segment.", ("Q-05", "Q-06"),
         {"field": TEXT, "offset_chars": COUNT, "length_chars": {"type": "integer", "minimum": 1, "maximum": 1048576}},
         object_schema({"part_id": TEXT, "field": TEXT, "offset_chars": COUNT, "text": TEXT,
            "total_chars": COUNT, "is_last": {"type": "boolean"}, "content_hash": TEXT,
            "source_refs": {"type": "array", "items": {"type": "object"}},
            "source_refs_total": COUNT, "source_refs_truncated": {"type": "boolean"},
            "source_refs_offset": COUNT, "source_refs_next": NULLTEXT}))]
    for operation, path, description, questions, extra, result in rows:
        registry.register(OperationSpec(operation, "GET", path, description, ("PRO-05", "SEQ-05", "APP-04"),
            questions, parameters(extra=extra), page_schema(result)),
            lambda arguments, op=operation: handler(op, arguments))
