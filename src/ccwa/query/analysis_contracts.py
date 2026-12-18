# feature_ids: APP-04, TOOL-01, TOOL-03, TOOL-04, TOOL-05, TOOL-07
"""The six specified analysis reads and their executable public payload schemas."""
from ccwa.core.schema import object_schema
from ccwa.analysis.stats import DIMENSIONS, USAGE
from ccwa.query.analysis_aggregate import CATEGORIES
from ccwa.query.analysis_service import ROUTES, BYTE_BUDGETS
from ccwa.query.job_contracts import job_schema
from ccwa.query.read_contracts import parameters, page_schema, TEXT, NULLTEXT, COUNT
from ccwa.query.registry import OperationSpec

OBJ = {"type": "object"}
BOOL = {"type": "boolean"}
OBJECTS = {"type": "array", "items": OBJ}
TEXTS = {"type": "array", "items": TEXT}


def counts():
    return {"step_count": COUNT, "usage": object_schema({key: object_schema({
        "sum": {"type": ["integer", "null"], "minimum": 0}, "known": COUNT, "missing": COUNT}) for key in USAGE})}


def search_hit():
    return object_schema({**{key: TEXT for key in ("step_id", "source_id", "part_id", "field", "zone", "snippet", "read_link")},
        "session_id": NULLTEXT, "client_session_id": NULLTEXT, "thread_id": NULLTEXT, "start_char": COUNT, "end_char": COUNT,
        "source_refs": OBJECTS, "source_refs_total": COUNT, "source_refs_truncated": BOOL,
        "match_kind": {"enum": ["literal", "fts"]}})


def error_group():
    return object_schema({**{key: TEXT for key in ("group_id", "raw_fingerprint", "display_fingerprint", "normalization_version",
        "first_seen", "last_seen", "raw_message")}, "details_link": NULLTEXT, "category": {"enum": ["network", "http", "protocol"]},
        "http_status": {"type": ["integer", "null"]}, "gateway_host": NULLTEXT, "count": COUNT,
        "session_ids": TEXTS, "sample_step_ids": TEXTS, "request_kinds": OBJ, "parameter_distribution": OBJECTS,
        "raw_message_truncated": BOOL, "raw_message_link": NULLTEXT, "coverage": OBJ})


def unknown_group():
    return object_schema({**{key: TEXT for key in ("group_id", "protocol_path", "handling", "responsibility",
        "first_seen", "last_seen", "reason_code")}, "details_link": NULLTEXT, "category": {"enum": list(CATEGORIES)},
        **{key: NULLTEXT for key in ("provider", "client", "evidence_rule", "event_type")},
        "occurrences": COUNT, "affected_steps": COUNT, "samples": OBJECTS, "coverage": OBJ})


def compare_result():
    change = object_schema({"kind": {"const": "change"}, "operation": {"enum": ["insert", "delete", "replace"]},
        **{key: COUNT for key in ("a_start", "a_end", "b_start", "b_end")}, "a_text": TEXT, "b_text": TEXT})
    structure = object_schema({"kind": {"const": "structure"}, "reason": TEXT})
    special = object_schema({"kind": {"const": "special_character"}, "side": {"enum": ["a", "b"]},
        "offset_chars": COUNT, "character": TEXT, "code_point": TEXT, "name": TEXT, "looks_like": NULLTEXT})
    return object_schema({**{key: TEXT for key in ("a_ref", "b_ref", "part", "normalization_version", "algorithm", "offset_basis")},
        "raw_equal": BOOL, "normalized_equal": BOOL, "sections": object_schema({"a": COUNT, "b": COUNT}),
        "alignment_limits": TEXTS,
        "section_links": object_schema({"a": NULLTEXT, "b": NULLTEXT}),
        "changes": {"type": "array", "items": {"oneOf": [change, structure]}},
        "special_characters": {"type": "array", "items": special}})


def result_part():
    text = object_schema({"kind": {"const": "text"}, "part_id": TEXT, "field": TEXT, "content_hash": TEXT,
        "total_chars": COUNT, "source_refs": OBJECTS, "read_link": TEXT, "offset_chars": COUNT,
        "text": TEXT, "is_last": BOOL})
    media = object_schema({"part_id": TEXT, "media_type": {}, "declared_mime": {}, "declared_size": {},
        "source_refs": OBJECTS, "read_link": TEXT, "raw_link": TEXT})
    binary = object_schema({"kind": {"const": "binary_reference"}, "part_id": TEXT, "content_hash": TEXT,
        "source_refs": OBJECTS, "read_link": TEXT, "media": {"type": "array", "items": media}})
    return object_schema({**{key: TEXT for key in ("tool_call_id", "occurrence_id", "step_id", "part_id", "pairing_state")},
                         "content": {"oneOf": [text, binary]}})


def register_analysis(registry, handler):
    listing = lambda schema: object_schema({"items": {"type": "array", "items": schema}})
    stats = object_schema({"groups": {"type": "array", "items": object_schema({"values": OBJ, **counts()})},
        "totals": object_schema(counts()), "dimensions": {"type": "array", "items": {"enum": list(DIMENSIONS)}},
        "denominators": object_schema({key: COUNT for key in USAGE}), "missing_counts": OBJ})
    rows = [
        ("search.list", "Find text with q and check index coverage.",
            ("Q-11", "Q-16"), "TOOL-07", {"q": {"type": "string", "minLength": 1, "maxLength": 1024},
            "match": {"enum": ["literal", "fts"]}, "zone": {"type": "array", "items": TEXT, "minItems": 1}},
            object_schema({"items": {"type": "array", "items": search_hit()}, "index_coverage": OBJ | {
                "description": "indexed_parts counts indexed text occurrences in the frozen scope and zones, independent of matching candidates; excluded_parts reports non-searchable parts"}})),
        ("stats.get", "Count steps and tokens. For tools use tools.list.",
            ("Q-03", "Q-07"), "TOOL-07", {"group_by": {"type": "array", "items": {"enum": list(DIMENSIONS)},
            "minItems": 1, "maxItems": 3, "uniqueItems": True}}, stats),
        ("errors.list", "Group failed requests and inspect counts.",
            ("Q-13",), "TOOL-05", {}, listing(error_group())),
        ("unknowns.list", "Group unknown protocol fields and events.",
            ("Q-14",), "TOOL-04", {"category": {"enum": list(CATEGORIES)}},
            object_schema({"items": {"type": "array", "items": unknown_group()}, "correlations_link": NULLTEXT})),
        ("compare.get", "Compare steps a and b by part, default system.",
            ("Q-09", "Q-12"), "TOOL-03", {"a": TEXT, "b": TEXT,
            "part": TEXT | {"description": "system (default), tools, system_and_tools, "
                "system_and_definitions (two steps, self-contained tool JSON without duplicate description/schema), "
                "parameters, request, response, or a returned part_id"},
            "normalize": BOOL}, compare_result()),
        ("instructions.list", "List detected instruction groups and their counts.",
            ("Q-09",), "TOOL-09", {}, object_schema({"items": {"type":"array", "items":object_schema({
            **{key:TEXT for key in ("group_id", "kind", "label", "content_hash", "preview", "read_link", "details_link")},
            **{key:COUNT for key in ("unicode_chars", "utf8_bytes", "occurrences", "step_count")}, "preview_truncated":BOOL})},
            "rules_version":TEXT, "limitations":TEXTS, "exhaustive": {"const":False}})),
        ("tools.result", "Read a tool result by occurrence_id.",
            ("Q-06",), "TOOL-01", {"occurrence_id": TEXT, "offset_chars": COUNT,
            "length_chars": {"type": "integer", "minimum": 1, "maximum": 1048576}}, result_part())]
    details = object_schema({"series": TEXT, "items": OBJECTS})
    for operation, summary, questions, feature, extras, result in rows:
        registry.register(OperationSpec(operation, "GET", ROUTES[operation], summary,
            (feature, "APP-04"), questions, parameters(extra=extras),
            page_schema({"oneOf": [result, details, object_schema({"job": job_schema()})]}), byte_budget=BYTE_BUDGETS[operation]),
            lambda arguments, op=operation: handler(op, arguments))
