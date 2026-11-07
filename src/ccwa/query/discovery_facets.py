# feature_ids: APP-02, APP-04, TOOL-07, NFR-11
"""Facet predicates share the normal Scope matcher and retain unknown membership."""
from dataclasses import replace

from ccwa.core.errors import AppError
from ccwa.query.cursors import canonical
from ccwa.query.filtering import matches
from ccwa.query.vocabulary import label_key

FIELDS = ("client", "protocol", "provider", "model", "status", "kind", "tool")
CAPABILITIES = {"protocol": "protocol", "provider": "protocol", "model": "protocol", "tool": "protocol", "kind": "timeline"}


def required(scope):
    result = {CAPABILITIES[field] for field in FIELDS if getattr(scope, field) and field in CAPABILITIES}
    if scope.session or scope.exclude_session or scope.client_session_id or scope.thread_id:
        result.add("timeline")
    return result


def require_filters(scope, context):
    missing = required(scope)-set(context["capabilities"])
    if missing and context["resolved_days"]:
        raise AppError("capability_unavailable", details={"required_capabilities": sorted(missing),
            "enabled_capabilities": context["capabilities"], "state": "not_enabled"})


def undecided(row, parsed):
    fields = set()
    if parsed is None:
        fields.update(("protocol", "provider", "model", "tool"))
    elif parsed["coverage"]["reasons"] or parsed["coverage"]["state"] in {"unsupported", "malformed"} or row.get("capture_state") == "partial":
        # A known scalar remains evidence; an unfinished list is not exhaustive.
        fields.update(field for field in ("protocol", "provider", "model") if row.get(field) is None)
        fields.add("tool")
    if row.get("membership") in {"not_computed", "pending"}:
        fields.update(("session", "exclude_session", "client_session_id", "thread_id", "kind"))
    if row.get("thread_id") is None:
        fields.add("thread_id")
    return fields


def match_state(row, scope, local, parsed, *, without=None):
    unknown = undecided(row, parsed)-{without}
    changes = {field: None if field in {"tool", "session", "exclude_session", "client_session_id", "thread_id"} else ()
               for field in unknown}
    if not matches(row, replace(scope, **changes), local, without=without):
        return False
    if any(getattr(scope, field) for field in unknown):
        return None
    return matches(row, scope, local, without=without)


def initial(fields, context):
    return {field: {"missing_count": 0, "not_computed_count": 0,
        "enabled": not context["resolved_days"] or CAPABILITIES.get(field) in (None, *context["capabilities"]),
        "total_items": 0} for field in fields}


def selected_values(scope, field):
    value = getattr(scope, field)
    return (value,) if field == "tool" and value is not None else value or ()


def add(batch, state, row, parsed, scope, local):
    for field in state["fields"]:
        meta = state["facets"][field]
        if not meta["enabled"]:
            continue
        match = match_state(row, scope, local, parsed, without=field)
        if match is False:
            continue
        if match is None or field in undecided(row, parsed):
            meta["not_computed_count"] += 1
            continue
        values = sorted({value for value in row.get("tool_names", ()) if value is not None}) if field == "tool" else [row.get(field)]
        values = [value for value in values if value is not None]
        if not values:
            meta["missing_count"] += 1
        for value in values:
            key = canonical(value).decode()
            item = batch.get("values/"+field, key) or {"value": value, "count": 0,
                "selected": value in selected_values(scope, field), "label_key": label_key(field, value)}
            item["count"] += 1
            batch.put("values/"+field, key, item)


def ensure_selected(batch, state, scope):
    for field in state["fields"]:
        if state["facets"][field]["enabled"]:
            for value in selected_values(scope, field):
                key = canonical(value).decode()
                batch.unique("values/"+field, key, {"value": value, "count": 0, "selected": True,
                    "label_key": label_key(field, value)})
