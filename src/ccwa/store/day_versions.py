# feature_ids: REC-08
"""Selected-day versions exclude unrelated catalog and derived-cache changes."""
from ccwa.store.db import opened


def versions(catalog, connection, refs):
    values = {}
    for ref in refs:
        source, day = str(ref.source_id), ref.day.isoformat()
        row = connection.execute("SELECT storage_class,state,raw_schema,raw_sha256 FROM days WHERE source_id=? AND day=?", (source, day)).fetchone()
        if row is None:
            values[source+":"+day] = None
            continue
        sequence = connection.execute("SELECT count(*),coalesce(max(ingest_seq),0) FROM ingest_receipts WHERE source_id=? AND day=? AND state IN ('pending','ready')", (source, day)).fetchone()
        with opened(catalog.path_for(ref), readonly=True) as raw:
            watermark = raw.execute("SELECT coalesce(max(commit_seq),0) FROM commits").fetchone()[0]
        values[source+":"+day] = {**dict(row), "exchanges": sequence[0], "ingest_seq": sequence[1], "commit_seq": watermark}
    return values
