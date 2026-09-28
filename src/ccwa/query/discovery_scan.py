# feature_ids: APP-02, APP-04, REC-04, REC-07, REC-08, TOOL-07
"""Catalog metadata and Scope-aware facets scan in resumable atomic units."""
from ccwa.core.ids import DayRef
from ccwa.query.analysis_scan import Checkpoint, add_coverage
from ccwa.query.discovery_facets import add, ensure_selected, match_state
from ccwa.store.discovery import source_rows, day_metadata, finalize_facets, read_records


def day_key(day):
    return f"{99999999-int(day.replace('-', '')):08}"


def metadata(service, run, context, state, check, writer):
    operation = run["options"]["operation"]
    if state.get("metadata_done"):
        return
    if operation == "sources.list":
        while rows := source_rows(service.raw.catalog, context, after=state.get("source_after", "")):
            for row in rows:
                check()
                with writer.batch() as batch:
                    batch.put("items", row["source_id"], row | {"local": row["source_id"] == str(service.raw.catalog.source_id),
                        "step_count": 0, "day_count": 0, "first_seen": None, "last_seen": None})
                    state["source_after"] = row["source_id"]
                    batch.save(state)
    elif operation == "sources.dates":
        roots = {(item["source_id"], item["day"]): item["generation_ref"] for item in context["cache_generation"]}
        watermarks = {(item["source_id"], item["day"]): item["commit_seq"] for item in context["commit_seq"]}
        for index in range(state.get("day_index", 0), len(context["resolved_days"])):
            check()
            day = context["resolved_days"][index]
            root = roots.get((day["source_id"], day["day"]))
            caps = service.derived.generation_info(DayRef(day["source_id"], day["day"]), root)["capabilities"] if root else ()
            item = day_metadata(service.raw.catalog, day["source_id"], day["day"], root, caps,
                watermarks[day["source_id"], day["day"]])
            with writer.batch() as batch:
                batch.put("items", day_key(day["day"]), item | {"step_count": 0, "first_seen": None, "last_seen": None})
                state["day_index"] = index+1
                batch.save(state)
    state["metadata_done"] = True
    with writer.batch() as batch:
        batch.save(state)


def inventory_add(batch, operation, row, record):
    key = row["source_id"] if operation == "sources.list" else day_key(record["day"])
    item = batch.get("items", key)
    if item is None:
        return
    item["step_count"] += 1
    item["first_seen"] = min(item["first_seen"] or row["started_at"], row["started_at"])
    item["last_seen"] = max(item["last_seen"] or row["started_at"], row["started_at"])
    if operation == "sources.list" and batch.unique("days/"+key, record["day"], {}):
        item["day_count"] += 1
    batch.put("items", key, item)


def scan(service, job, run, context, scope):
    if run["done"]:
        return
    state, operation = run["state"], run["options"]["operation"]
    check = Checkpoint(service, job, context, state)
    with service.cache.writer(run["id"]) as writer:
        metadata(service, run, context, state, check, writer)
        while not state.get("scan_done"):
            with service.derived.read_session():
                records = read_records(service.raw, context, limit=16, before_ingest_seq=state["before"])
                if not records:
                    state["scan_done"] = True
                    break
                for record in records:
                    check()
                    row, predicate, parsed, _ = service.reads.project(record, context)
                    with writer.batch() as batch:
                        state["coverage"]["scanned"] += 1
                        matched = match_state(predicate, scope, str(service.raw.catalog.source_id), parsed)
                        if matched is not False:
                            add_coverage(state["coverage"], row)
                        if matched is None:
                            state["uncertain"] += 1
                        if operation == "ui.filters.get":
                            add(batch, state, predicate, parsed, scope, str(service.raw.catalog.source_id))
                        elif matched:
                            inventory_add(batch, operation, row, record)
                        state["before"] = record["ingest_seq"]
                        batch.save(state)
                    check.completed = state["coverage"]["scanned"]
        with writer.batch() as batch:
            if state["uncertain"]:
                state["coverage"].update(selected=None, complete=False)
            if operation == "ui.filters.get":
                ensure_selected(batch, state, scope)
                disabled = [field for field, value in state["facets"].items() if not value["enabled"]]
                if disabled:
                    state["coverage"].update(complete=False)
                    state["coverage"]["reasons"] = sorted(set(state["coverage"]["reasons"]+["not_enabled:"+field for field in disabled]))
            batch.save(state)
    if operation == "ui.filters.get":
        finalize_facets(service.cache, run["id"], state, check)
    with service.cache.batch(run["id"]) as batch:
        batch.save(state, done=True)
    job.checkpoint("scan", state["coverage"]["scanned"], unit="steps")
