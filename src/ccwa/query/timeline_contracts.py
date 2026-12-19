# feature_ids: SEQ-01, SEQ-03, SEQ-04, TOOL-01, APP-04
"""Executable contracts for frozen sessions, graphs and call occurrences."""
from ccwa.core.schema import object_schema
from ccwa.query.registry import OperationSpec
from ccwa.query.read_contracts import parameters, page_schema, TEXT, NULLTEXT, COUNT

OBJ = {"type": "object"}
ANY = {}
NUMBER = {"type": ["number", "null"]}
TEXTS = {"type": "array", "items": TEXT}
OBJECTS = {"type": "array", "items": OBJ}


def session_schema(*, counts=False):
    detail = ({"actor_id_count": COUNT, "subagent_step_count": COUNT} if counts else
              {"input_preview": NULLTEXT, "preview_step_id": NULLTEXT, "last_input_preview": NULLTEXT,
               "preview_basis": TEXT, "actors": TEXTS})
    return object_schema({"session_id": TEXT, "source_id": TEXT, "client": TEXT, "client_session_id": NULLTEXT,
        "first_seen_at": TEXT, "last_seen_at": TEXT, "step_count": COUNT, "last_input_at": NULLTEXT,
        "turn_count": COUNT, "tool_count": COUNT, "error_count": COUNT, **detail,
        "membership_state": {"const": "computed"}, "coverage": OBJ})


def turn_schema():
    return object_schema({"turn_id": TEXT, "branch_id": TEXT, "input_refs": OBJECTS,
        "ordinal": {"type": "integer", "minimum": 1}, "input_preview": NULLTEXT,
        "preview_basis": {"enum": ["new_input", "last_visible_user_text", "unavailable"]}, "preview_step_id": NULLTEXT,
        "origin": TEXT, "origin_basis": TEXT, "boundary": TEXT, "step_ids": TEXTS,
        "end_state": TEXT, "coverage": TEXTS, "tool_call_ids": TEXTS, "last_termination": NULLTEXT})


def call_schema():
    return object_schema({"tool_call_id": TEXT, "step_id": TEXT, "part_id": TEXT,
        "candidate_index": COUNT, "ordinal": COUNT, "call_id": NULLTEXT, "name": NULLTEXT, "namespace": NULLTEXT,
        "execution": TEXT, "input_ref": OBJ, "parameters_ready_at": {"type": ["object", "null"]},
        "state": TEXT, "result_occurrences": TEXTS, "pairing_evidence": OBJECTS, "reasons": TEXTS,
        "input_link": TEXT, "visible_result_count": COUNT, "result_occurrences_complete": {"type":"boolean"}})


def aggregate_schema():
    counts = ("observed_calls", "history_only_calls", "paired_calls", "pending_calls", "ambiguous_calls",
              "reported_error_results", "result_occurrences", "distinct_results")
    return object_schema({"name": NULLTEXT, "namespace": NULLTEXT, **{name: COUNT for name in counts},
        "result_bytes": object_schema({"sum": NUMBER, "mean": NUMBER, "max": NUMBER}),
        "sample_calls": TEXTS, "coverage": OBJ})


def changes_table_schema():
    return object_schema({"fields":{"const":"changes"}, "columns":TEXTS,
        "rows":{"type":"array", "items":{"type":"array", "minItems":10, "maxItems":10,
            "prefixItems":[COUNT, COUNT, COUNT, COUNT, {"type":["integer","null"]},
                           COUNT, COUNT, COUNT, TEXTS, {"type":["integer","null"]}]}},
        "dictionaries":object_schema({"states":TEXTS, "step_ids":TEXTS})})


def timing_schema():
    return object_schema({"fields": {"const": "timing"}, "columns": TEXTS,
        "rows": {"type": "array", "items": {"type": "array", "minItems": 9, "maxItems": 9,
            "prefixItems": [TEXT, COUNT, COUNT, NUMBER, NUMBER, NUMBER, NUMBER,
                {"type": "array", "items": NUMBER}, {"type": "array", "items": COUNT}]}},
        "dictionaries": object_schema({"states": TEXTS, "missing_reasons": TEXTS})})


def register_timeline(registry, handler):
    from ccwa.query.job_contracts import job_schema
    listing = lambda schema: object_schema({"items": {"type": "array", "items": schema}})
    node = object_schema({"step_id": TEXT, "lane_id": TEXT, "turn_id": NULLTEXT,
        "started_at": {"type": ["object", "null"]}, "ended_at": {"type": ["object", "null"]},
        "kind": TEXT, "status": TEXT, "timing_ref": TEXT, "clock_discontinuity": {"type": "boolean"},
        "ingest_seq": COUNT, "input_preview": NULLTEXT,
        "preview_basis": {"enum": ["new_input", "last_visible_user_text", "unavailable"]}})
    graph = object_schema({name: OBJECTS for name in ("lanes", "edges", "groups", "external_refs")} |
        {"nodes": {"type": "array", "items": node}, "coverage": OBJ})
    relations = object_schema({"fields": {"const": "relations"}, "items": OBJECTS,
        "recorded_only": {"const": True}, "total_items": COUNT})
    rows = [
        ("sessions.list", "List sessions or match a native client_session_id.",
            "/api/sessions", ("Q-03", "Q-17"),
            {"q": {"type": "string", "minLength": 1, "maxLength": 256}, "order": {"enum": ["recent", "recent_input"]},
             "fields": {"enum": ["counts"], "description": "Q-03: omit input previews and actor lists. Count distinct reported actor IDs and classified subagent steps separately. Neither is an agent count."}},
            {"oneOf": [listing(session_schema()), object_schema({"fields": {"const": "counts"},
                "items": {"type": "array", "items": session_schema(counts=True)}})]}, 20),
        ("sessions.get", "Read a session, its turns and unresolved steps.",
            "/api/sessions/{id}", ("Q-04",), {}, object_schema({"session": session_schema(),
            "turns": {"type": "array", "items": turn_schema(), "description": "Page-local turns; turns and unresolved_step_ids share limit and next.page."},
            "unresolved_step_ids": TEXTS | {"description": "Page-local unresolved references after turns; total is session.coverage.unresolved_turn_steps. Follow next.page for both arrays."}}), 50),
        ("sessions.turns", "Page turns with step_ids and tool_call_ids.",
            "/api/sessions/{id}/turns", ("Q-04",), {}, listing(turn_schema()), 50),
        ("sessions.timeline", "Read a graph or fields=relations for subagents.",
            "/api/sessions/{id}/timeline", ("Q-10",),
            {"turn_id": {"type": "string", "minLength": 1, "maxLength": 512},
             "fields": {"enum": ["graph", "relations"], "description": "Q-10: relations returns evidenced triggers, reported parents and unresolved subjects. Unresolved trigger subjects include missing_relations: trigger and, when absent, parent_executor for executors or parent_session for sessions. Shared session membership does not establish an executor parent. unresolved_requests groups requests with missing executor identity; step_count is not an agent count, agent_count stays null, step_refs may be truncated. Use its session_id with graph pagination to locate all requests. Default graph is paginated."}},
            {"oneOf": [graph, relations]}, 50),
        ("tools.list", "Use session=session_...&group_by=tool for call totals.",
            "/api/tool-calls", ("Q-06", "Q-07", "Q-16"), {"group_by": {"enum": ["tool", "none"],
                "description": "List calls in reverse ingestion order by default. Set group_by=tool to aggregate names within the selected scope."}},
            listing({"oneOf": [call_schema(), aggregate_schema()]}), 50),
        ("tools.get", "Read call input and distinct results by default.",
            "/api/tool-calls/{id}", ("Q-06",),
            {"occurrences":{"enum":["distinct","all"], "description":"Q-06 defaults to distinct results; all paginates every history occurrence. call.result_occurrences and pairing_evidence describe the returned page; visible_result_count counts the full scope."}}, object_schema({"call": call_schema(),
            "input": object_schema({"text": TEXT, "total_chars": COUNT, "is_last": {"type": "boolean"},
                "content_hash": TEXT, "read_link": TEXT}),
            "results": OBJECTS, "result_return_gaps": OBJECTS, "observed_only": {"const": True}}), 50)]
    for operation, summary, path, questions, extra, result, limit in rows:
        registry.register(OperationSpec(operation, "GET", path, summary,
            ("SEQ-01", "SEQ-03", "TOOL-01", "APP-04"), questions, parameters(extra=extra),
            page_schema({"oneOf": [result, object_schema({"job": job_schema()})]}),
            item_limit=limit), lambda arguments, op=operation: handler(op, arguments))
