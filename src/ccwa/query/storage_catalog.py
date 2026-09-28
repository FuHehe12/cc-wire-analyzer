# feature_ids: REC-07, REC-08, APP-02, NFR-07
"""Native data-management directory with immutable, bounded continuation pages."""
import asyncio
from datetime import datetime, timezone
from urllib.parse import urlencode

from ccwa.core.errors import AppError
from ccwa.core.schema import object_schema
from ccwa.query.cursors import Cursors, canonical
from ccwa.query.filtering import coverage
from ccwa.query.read_contracts import page_schema
from ccwa.query.registry import OperationSpec
from ccwa.store.catalog_inventory import inventory
from ccwa.store.query_pages import QueryPages


class StorageCatalog:
    def __init__(self, catalog, artifacts):
        self.catalog, self.pages, self.cursors = catalog, QueryPages(artifacts), Cursors()

    def start(self):
        self.pages.start()
        return self

    async def execute(self, arguments):
        return await asyncio.to_thread(self.read, arguments)

    def read(self, arguments):
        args = {key: value for key, value in arguments.items() if key != "_context"}
        token = args.pop("cursor", None)
        operation = "ui.storage.catalog"
        if token:
            cursor = self.cursors.decode(token, operation)
            value = self.pages.get(cursor["s"])
            options = value["metadata"]["options"]
            if any(options.get(key) != item for key, item in args.items()):
                raise AppError("cursor_mismatch")
            self.cursors.verify(cursor, options, cursor["b"])
            offset = cursor["p"]["offset"]
        else:
            options = {"limit": 100, "max_bytes": 65536, **args}
            value = self.pages.get(inventory(self.catalog, self.pages, options))
            offset = 0
        rows = self.pages.rows(value["snapshot_id"], offset=offset, limit=options["limit"]+1)
        selected = []
        for row in rows[:options["limit"]]:
            candidate = self.response(value, options, selected+[row], offset+len(selected)+1)
            if len(canonical(candidate)) > options["max_bytes"]:
                break
            selected.append(row)
        if rows and not selected:
            raise AppError("input_too_large", details={"field": "max_bytes"})
        return self.response(value, options, selected, offset+len(selected) if len(rows)>len(selected) else None)

    def response(self, value, options, rows, next_offset):
        meta, next_link = value["metadata"], None
        if next_offset is not None:
            token = self.cursors.encode("ui.storage.catalog", value["snapshot_id"], {"offset": next_offset},
                params=options, expires_at=value["expires_at"]/1_000_000, budget=options)
            next_link = "/api/ui/storage/catalog?"+urlencode({"cursor": token})
        stats = coverage([]) | {"selected": value["row_count"], "scanned": value["row_count"]}
        return {"data": {"sources": meta["sources"], "days": rows, "catalog_revision": meta["catalog_revision"],
                "size_basis": "observed_file_lengths_shared_artifacts_database", "usage": meta["usage"]},
            "snapshot_id": value["snapshot_id"], "as_of": datetime.fromtimestamp(value["created_at"]/1e6, timezone.utc).isoformat(),
            "coverage": stats, "truncated": next_offset is not None, "next": {"page": next_link, "parts": []}}


def register_storage_catalog(registry, handler):
    text, count = {"type": "string"}, {"type": "integer", "minimum": 0}
    source = object_schema({"source_id": {"type": "string", "format": "uuid"}, "display_name": text, "host": {"type": ["string", "null"]}})
    day = object_schema({"source_id": {"type": "string", "format": "uuid"}, "day": {"type": "string", "format": "date"},
        "storage_class": text, "state": text, "raw_schema": count, "steps": count,
        "bytes": {"type": ["integer", "null"], "minimum": 0}, "available": {"type": "boolean"}})
    usage = object_schema({**{key: count for key in ("captures_bytes", "derived_bytes", "snapshots_and_jobs_bytes",
        "logs_bytes", "other_bytes", "total_bytes", "unavailable_entries")}, "complete": {"type": "boolean"}})
    registry.register(OperationSpec("ui.storage.catalog", "GET", "/api/ui/storage/catalog",
        "Browse actual source/day storage entries. Frozen membership; file sizes are observations, not deletion promises.",
        ("REC-07", "REC-08", "APP-02"), (), object_schema({"cursor": text,
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
            "max_bytes": {"type": "integer", "minimum": 1024, "maximum": 1048576}}, []),
        page_schema(object_schema({"sources": {"type": "array", "items": source}, "days": {"type": "array", "items": day},
            "catalog_revision": count, "size_basis": text, "usage": usage})), audience="ui", capability="ui", formats=("json",)), handler)
