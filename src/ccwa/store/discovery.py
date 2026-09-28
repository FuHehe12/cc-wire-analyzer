# feature_ids: REC-04, REC-07, REC-08, APP-02, APP-04
"""Bounded catalog reads for source discovery and newly ready facts."""
from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef, ExchangeKey
from ccwa.store.db import opened, canonical, schema_version
from ccwa.store.read_session import FactReadSession


def prepare(catalog):
    with opened(catalog.path) as connection:
        schema_version(connection)
        connection.execute("""CREATE INDEX IF NOT EXISTS discovery_ready_revision
          ON ingest_receipts(ready_catalog_revision DESC,ingest_seq DESC) WHERE state='ready'""")


def read_records(raw, context, *, limit=16, before_ingest_seq=None):
    with FactReadSession(raw, maximum=2) as session:
        return session.list_records_at(context, limit=limit, before_ingest_seq=before_ingest_seq)


def new_records(raw, baseline, current, *, before=None, limit=16):
    upper = before or {"ready_catalog_revision": current["catalog_revision"]+1, "ingest_seq": 2**63-1}
    with opened(raw.catalog.path, readonly=True) as connection:
        schema_version(connection)
        rows = connection.execute("""SELECT r.* FROM ingest_receipts r JOIN exchange_locations e
          ON r.source_id=e.source_id AND r.exchange_id=e.exchange_id
          WHERE r.state='ready' AND r.ready_catalog_revision>? AND r.ready_catalog_revision<=?
          AND (r.ready_catalog_revision,r.ingest_seq)<(?,?) AND EXISTS(SELECT 1 FROM json_each(?) d
            WHERE json_extract(d.value,'$.source_id')=r.source_id AND json_extract(d.value,'$.day')=r.day)
          ORDER BY r.ready_catalog_revision DESC,r.ingest_seq DESC LIMIT ?""", (baseline["catalog_revision"], current["catalog_revision"],
            upper["ready_catalog_revision"], upper["ingest_seq"], canonical(current["resolved_days"]), limit)).fetchall()
    watermarks = {(item["source_id"], item["day"]): item["commit_seq"] for item in current["commit_seq"]}
    with FactReadSession(raw, maximum=2) as session:
        return [session.get_exchange(ExchangeKey(row["source_id"], row["exchange_id"]),
            as_of_commit_seq=watermarks[row["source_id"], row["day"]]) | {"ready_catalog_revision": row["ready_catalog_revision"]}
            for row in rows]


def source_rows(catalog, context, *, after="", limit=32):
    chosen = context["scope"]["source"]
    chosen = str(catalog.source_id) if chosen == "local" else chosen
    with opened(catalog.path, readonly=True) as connection:
        schema_version(connection)
        return [dict(row) for row in connection.execute("""SELECT s.* FROM sources s
          WHERE s.source_id>? AND (?='all' OR s.source_id=?) AND (s.source_id=? OR EXISTS(
            SELECT 1 FROM ingest_receipts r WHERE r.source_id=s.source_id AND r.state='ready'
              AND r.ready_catalog_revision<=?)) ORDER BY s.source_id LIMIT ?""",
            (after, chosen, chosen, str(catalog.source_id), context["catalog_revision"], limit))]


def day_metadata(catalog, source, day, generation, capabilities, expected_watermark):
    ref = DayRef(source, day)
    with opened(catalog.path, readonly=True) as connection:
        row = connection.execute("SELECT * FROM days WHERE source_id=? AND day=?", (source, day)).fetchone()
    if row is None or row["state"] != "ready":
        raise AppError("cursor_expired", details={"reason": "day_removed"})
    path = catalog.path_for(ref)
    size, available = 0, True
    for suffix in ("", "-wal", "-shm"):
        try:
            size += path.with_name(path.name+suffix).stat().st_size
        except FileNotFoundError:
            if not suffix:
                available = False
    parsed_watermark = next((item["commit_seq"] for item in generation["raw_watermarks"]
        if item["source_id"] == source and item["day"] == day), 0) if generation else None
    cache_state = "not_computed" if generation is None else "ready" if parsed_watermark >= expected_watermark else "building"
    return {"source_id": source, "day": day, "storage_class": row["storage_class"], "state": row["state"],
        "raw_schema": row["raw_schema"], "bytes": size if available else None, "available": available,
        "cache_state": cache_state, "capabilities": list(capabilities),
        "size_basis": "observed_whole_day_database_and_sidecars"}


def finalize_facets(cache, run, state, check):
    """Sort in SQLite, never collect an unbounded candidate dictionary in Python."""
    target = cache.run_path(run)
    with opened(target, readonly=True) as reader, cache.writer(run) as writer:
        for number, field in enumerate(state["fields"]):
            metadata = state["facets"][field]
            with writer.batch() as batch:
                batch.clear("items/"+field)
                query = reader.execute("""SELECT payload FROM analysis_rows WHERE run_id=? AND series=?
                  ORDER BY CAST(json_extract(payload,'$.count') AS INTEGER) DESC,json_extract(payload,'$.value')""",
                  (run, "values/"+field))
                count = 0
                for row in query:
                    check()
                    import json
                    item = json.loads(row[0])
                    if item["selected"] and not item["count"] and metadata["not_computed_count"]:
                        item["count"] = None
                    batch.put("items/"+field, f"{count:020}", item)
                    count += 1
                metadata["total_items"] = count
                batch.save(state)
