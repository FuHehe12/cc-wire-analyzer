# feature_ids: REC-07, REC-08, APP-02, NFR-07
"""Freeze the catalog directory; filesystem sizes are explicit observations."""
from ccwa.store.db import opened
from ccwa.store.storage_usage import usage


def inventory(catalog, pages, options):
    with opened(catalog.path, readonly=True) as connection:
        connection.execute("BEGIN")
        revision = connection.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]
        sources = [dict(row) for row in connection.execute("SELECT * FROM sources ORDER BY source_id")]
        def rows():
            for row in connection.execute("""SELECT d.*,count(e.exchange_id) AS steps FROM days d
              LEFT JOIN exchange_locations e ON d.source_id=e.source_id AND d.day=e.day
              GROUP BY d.source_id,d.day ORDER BY d.day DESC,d.source_id"""):
                source, day = row["source_id"], row["day"]
                root = catalog.root/"local"/day if row["storage_class"] == "local" else catalog.root/"imports"/source/day
                size, available = 0, True
                for name in ("raw.sqlite", "raw.sqlite-wal", "raw.sqlite-shm"):
                    try:
                        size += (root/name).stat().st_size
                    except FileNotFoundError:
                        if name == "raw.sqlite":
                            available = False
                yield {"source_id": source, "day": day, "storage_class": row["storage_class"],
                    "state": row["state"], "raw_schema": row["raw_schema"], "steps": row["steps"],
                    "bytes": size if available else None, "available": available}
        return pages.create({"options": options, "catalog_revision": revision, "sources": sources,
                             "usage": usage(catalog.root)}, rows())
