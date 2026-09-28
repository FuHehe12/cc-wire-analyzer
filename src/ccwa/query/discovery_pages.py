# feature_ids: APP-02, APP-04, TOOL-07, REC-04
"""Candidate limits count values across fields; every continuation keeps one snapshot."""
from ccwa.core.errors import AppError
from ccwa.query.cursors import canonical


def page(service, operation, context, scope, request, options, path, position, run):
    if operation == "ui.filters.get":
        return facets(service, operation, context, scope, request, options, path, position, run)
    rows = service.cache.rows(run["id"], "items", after=position.get("after", ""), limit=request.limit+1)
    selected = rows[:request.limit]
    while True:
        more = len(rows) > len(selected)
        link = service.link(operation, context, scope, request, options, path,
            position | {"after": selected[-1]["key"]}) if more and selected else None
        result = service.reads.envelope({"items": [row["data"] for row in selected], "scope": scope.to_dict()},
            context, run["state"]["coverage"], link)
        if len(canonical(result)) <= request.max_bytes:
            return result
        if len(selected) <= 1:
            raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_directory_budget"})
        selected = selected[:len(selected)//2]


def facets(service, operation, context, scope, request, options, path, position, run):
    state = run["state"]
    number, after = position.get("field", 0), position.get("after", "")
    take = request.limit
    while True:
        result, remaining, index, key = [], take, number, after
        while index < len(state["fields"]):
            field = state["fields"][index]
            meta = state["facets"][field]
            rows = service.cache.rows(run["id"], "items/"+field, after=key, limit=remaining+1)
            selected = rows[:remaining]
            more = len(rows) > len(selected)
            result.append({"field": field, "items": [row["data"] for row in selected],
                "missing_count": meta["missing_count"], "not_computed_count": meta["not_computed_count"],
                "complete": not more and meta["enabled"] and meta["not_computed_count"] == 0})
            remaining -= len(selected)
            if more:
                key = selected[-1]["key"] if selected else key
                break
            index, key = index+1, ""
            if not remaining:
                break
        link = service.link(operation, context, scope, request, options, path,
            position | {"field": index, "after": key}) if index < len(state["fields"]) else None
        output = service.reads.envelope({"scope": scope.to_dict(), "facets": result}, context,
            state["coverage"], link)
        if len(canonical(output)) <= request.max_bytes:
            return output
        if take <= 1:
            raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_facet_budget"})
        take //= 2
