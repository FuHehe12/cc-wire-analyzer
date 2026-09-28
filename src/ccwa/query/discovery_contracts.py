# feature_ids: APP-02, APP-04, REC-04, REC-07, REC-08, REC-09, TOOL-07
"""Only the five already specified operations; facets/count are payloads, not aliases."""
from ccwa.core.schema import object_schema
from ccwa.query.discovery_facets import FIELDS
from ccwa.query.discovery_service import ROUTES
from ccwa.query.job_contracts import job_schema
from ccwa.query.read_contracts import parameters, page_schema, TEXT, NULLTEXT, COUNT
from ccwa.query.registry import OperationSpec

BOOL = {"type": "boolean"}
OBJ = {"type": "object"}
TEXTS = {"type": "array", "items": TEXT}


def register_discovery(registry, handler):
    source = object_schema({"source_id": {"type": "string", "format": "uuid"}, "display_name": TEXT,
        "host": NULLTEXT, "local": BOOL, "step_count": COUNT, "day_count": COUNT,
        "first_seen": NULLTEXT, "last_seen": NULLTEXT})
    day = object_schema({"source_id": {"type": "string", "format": "uuid"}, "day": {"type": "string", "format": "date"},
        **{field: TEXT for field in ("storage_class", "state", "cache_state", "size_basis")}, "raw_schema": COUNT,
        "bytes": {"type": ["integer", "null"], "minimum": 0}, "available": BOOL, "capabilities": TEXTS,
        "step_count": COUNT, "first_seen": NULLTEXT, "last_seen": NULLTEXT})
    option = object_schema({"value": TEXT, "label_key": NULLTEXT, "count": {"type": ["integer", "null"], "minimum": 0}, "selected": BOOL})
    facet = object_schema({"field": {"enum": list(FIELDS)}, "items": {"type": "array", "items": option},
        "complete": BOOL, "missing_count": COUNT, "not_computed_count": COUNT})
    filters = object_schema({"scope": OBJ, "facets": {"type": "array", "items": facet}})
    changes = object_schema({"new_count": COUNT, "pending_count": COUNT, "complete": BOOL,
        "baseline_ingest_seq": COUNT, "latest_ingest_seq": COUNT})
    vocab = object_schema({"version": TEXT, "unchanged": BOOL, "terms": {"type": "array", "items": object_schema({
        "key": TEXT, "labels": object_schema({"zh": TEXT, "en": TEXT, "ja": TEXT}), "definition_key": NULLTEXT})}})
    for operation, schema, features, questions, summary in (
        ("sources.list", source, ("REC-04", "REC-07", "APP-04"), ("Q-16",), "List sources and Scope-filtered counts across retained dates."),
        ("sources.dates", day, ("REC-04", "REC-08", "APP-04"), ("Q-16",), "List a source's retained dates; byte sizes describe the whole day file.")):
        registry.register(OperationSpec(operation, "GET", ROUTES[operation], summary, features, questions, parameters(),
            page_schema({"oneOf": [object_schema({"scope": OBJ, "items": {"type": "array", "items": schema}}),
                object_schema({"job": job_schema()})]})), lambda arguments, op=operation: handler(op, arguments))
    registry.register(OperationSpec("ui.filters.get", "GET", ROUTES["ui.filters.get"],
        "Read Scope-wide candidate counts, removing only each facet's own selection.", ("APP-02", "TOOL-07"), (),
        parameters(extra={"fields": {"type": "array", "items": {"enum": list(FIELDS)}, "minItems": 1, "uniqueItems": True}}),
        page_schema({"oneOf": [filters, object_schema({"job": job_schema()})]}), audience="ui", capability="ui"),
        lambda arguments: handler("ui.filters.get", arguments))
    count_params = {key: schema for key, schema in parameters()["properties"].items()
                    if key in {"snapshot_id", "cursor", "limit", "max_bytes", "view", "format"}}
    registry.register(OperationSpec("ui.steps.changes", "GET", ROUTES["ui.steps.changes"],
        "Count newly ready facts against a steps.list baseline; continuation values are cumulative.", ("APP-02", "REC-09"), (),
        object_schema(count_params, []), page_schema(changes), audience="ui", capability="ui"),
        lambda arguments: handler("ui.steps.changes", arguments))
    registry.register(OperationSpec("vocabulary.get", "GET", "/api/vocabulary", "Read versioned Chinese, English and Japanese business terminology.",
        ("APP-04",), ("Q-01",), object_schema({"version": {"type": "string", "maxLength": 128},
            "format": {"enum": ["json", "markdown", "html"]}}, []), page_schema(vocab)),
        lambda arguments: handler("vocabulary.get", arguments))
