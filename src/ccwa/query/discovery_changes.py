# feature_ids: APP-02, APP-04, REC-09, NFR-11
"""Newly ready facts, including low-sequence late confirmations; never a seq delta."""
import time
from datetime import datetime, timezone

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.scope import PageRequest, parse_scope_page
from ccwa.query.analysis_scan import add_coverage
from ccwa.query.cursors import canonical
from ccwa.query.discovery_facets import match_state
from ccwa.query.filtering import coverage
from ccwa.query.reads import restored_scope
from ccwa.store.discovery import new_records


def count_new(service, arguments):
    operation = "ui.steps.changes"
    args = {key: value for key, value in arguments.items() if key != "_context"}
    if set(args)-{"snapshot_id", "cursor", "limit", "max_bytes", "view", "format"}:
        raise bad_parameter("parameters", "unsupported_parameter")
    cursor = service.cursors.decode(args["cursor"], operation) if args.get("cursor") else None
    if cursor:
        options, budget, position = cursor["p"]["options"], cursor["b"], cursor["p"]
        baseline = service.derived.get_snapshot(options["baseline"])
        context = service.derived.get_snapshot(cursor["s"])
        scope = restored_scope(context["scope"])
        for key, value in args.items():
            expected = options["baseline"] if key == "snapshot_id" else budget.get(key)
            if key != "cursor" and value != expected:
                raise AppError("cursor_mismatch", details={"field": key})
        service.cursors.verify(cursor, {"scope": scope.to_dict(), "options": options, "path": {}}, budget)
        page = PageRequest(**budget)
    else:
        if not args.get("snapshot_id"):
            raise bad_parameter("snapshot_id", "required_steps_baseline")
        _, page = parse_scope_page(args, now=datetime.now(timezone.utc), default_range="object", supported_filters=())
        baseline = service.derived.get_snapshot(args["snapshot_id"])
        if baseline["operation"] != "steps.list":
            raise bad_parameter("snapshot_id", "expected_steps_list_snapshot")
        scope = restored_scope(baseline["scope"])
        context = service.derived.freeze(scope.to_dict(), operation, "new_ready_ingest_desc", service.reads.resolve_days(scope),
            lifetime_seconds=max(.001, (baseline["expires_at"]-service.derived.clock_us())/1_000_000))
        options = {"baseline": baseline["snapshot_id"]}
        position = {"before": None, "new_count": 0, "pending_count": 0, "stats": coverage([])}
    stats = position["stats"]
    before, confirmed, pending = position["before"], position["new_count"], position["pending_count"]
    deadline, scanned, finished = time.monotonic()+.1, 0, False
    with service.derived.read_session():
        while scanned < 10000 and time.monotonic() < deadline:
            records = new_records(service.raw, baseline, context, before=before, limit=min(16, 10000-scanned))
            if not records:
                finished = True
                break
            for record in records:
                row, predicate, parsed, _ = service.reads.project(record, context)
                match = match_state(predicate, scope, str(service.raw.catalog.source_id), parsed)
                stats["scanned"] += 1
                scanned += 1
                if match is not False:
                    add_coverage(stats, row)
                    confirmed += match is True
                    pending += match is None
                before = {key: record[key] for key in ("ready_catalog_revision", "ingest_seq")}
                if time.monotonic() >= deadline:
                    break
    next_position = {"before": before, "new_count": confirmed, "pending_count": pending, "stats": stats}
    link = service.link(operation, context, scope, page, options, {}, next_position) if not finished else None
    visible = stats | {"reasons": list(stats["reasons"])}
    if pending or not finished:
        visible.update(selected=None, complete=False)
        visible["reasons"] = sorted(set(visible["reasons"]+(["scope_not_computed"] if pending else [])+
                                       (["scan_pending"] if not finished else [])))
    data = {"new_count": confirmed, "pending_count": pending, "complete": finished and pending == 0,
        "baseline_ingest_seq": baseline["max_ready_ingest_seq"], "latest_ingest_seq": context["max_ready_ingest_seq"]}
    result = service.reads.envelope(data, context, visible, link)
    if len(canonical(result)) > page.max_bytes:
        raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_count_budget"})
    return result
