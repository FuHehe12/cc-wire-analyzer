# feature_ids: TOOL-03, APP-04, NFR-07
"""Immutable snapshot outlines and bounded UTF-8 content pages."""
import asyncio
from datetime import datetime, timezone
from urllib.parse import urlencode, quote

from ccwa.core.text_boundary import page_text
from ccwa.core.errors import AppError
from ccwa.core.schema import object_schema
from ccwa.query.cursors import Cursors, canonical
from ccwa.query.filtering import coverage
from ccwa.query.registry import OperationSpec
from ccwa.query.read_contracts import page_schema
from ccwa.query.management_contracts import snapshot_schema
from ccwa.store.query_pages import QueryPages


class SnapshotReads:
    def __init__(self, snapshots):
        self.snapshots = snapshots
        self.pages = QueryPages(snapshots.artifacts)
        self.cursors = Cursors()

    def start(self):
        self.pages.start()
        return self

    async def execute(self, operation, arguments):
        return await asyncio.to_thread(self.read, operation, arguments)

    def read(self, operation, arguments):
        args = dict(arguments)
        path = args.pop("_context", {}).get("path", {})
        token = args.pop("cursor", None)
        if token:
            cursor = self.cursors.decode(token, operation)
            value = self.pages.get(cursor["s"])
            options = value["metadata"]["options"]
            if value["metadata"]["path"] != path or any(options.get(k) != v for k, v in args.items()):
                raise AppError("cursor_mismatch")
            self.cursors.verify(cursor, {"options": options, "path": path}, cursor["b"])
            offset = cursor["p"]["offset"]
        else:
            options = {"limit": 50, "max_bytes": 65536, "format": "json", **args}
            metadata = {"options": options, "path": path, "operation": operation}
            if operation == "snapshots.list":
                def items():
                    before = None
                    while True:
                        batch = self.snapshots.list(q=options.get("q"), tag=options.get("tag"), before=before, limit=1000)
                        yield from batch
                        if len(batch) < 1000:
                            break
                        before = batch[-1]["prompt_snapshot_id"]
                rows = items()
            else:
                snapshot = self.snapshots.get(path["id"])
                metadata["snapshot"] = {key: item for key, item in snapshot.items() if key != "sections"}
                rows = snapshot["sections"]
                if operation == "snapshots.part":
                    rows = [section for section in rows if section["section_id"] == path["part"]]
                    if not rows:
                        raise AppError("not_found")
            sid = self.pages.create(metadata, rows)
            value, offset = self.pages.get(sid), options.get("offset_chars", 0) if operation == "snapshots.part" else 0
        if operation == "snapshots.part":
            return self.part(operation, value, options, path, offset)
        rows = self.pages.rows(value["snapshot_id"], offset=offset, limit=options["limit"]+1)
        selected = []
        for row in rows[:options["limit"]]:
            selected.append(row)
            candidate = self.response(operation, value, options, path, selected, offset+len(selected))
            if len(canonical(candidate)) > options["max_bytes"]:
                selected.pop()
                break
        if rows and not selected:
            raise AppError("input_too_large", details={"field": "max_bytes"})
        more = len(rows) > len(selected)
        return self.response(operation, value, options, path, selected, offset+len(selected) if more else None)

    def link(self, operation, value, options, path, offset):
        token = self.cursors.encode(operation, value["snapshot_id"], {"offset": offset},
            params={"options": options, "path": path}, expires_at=value["expires_at"]/1_000_000,
            budget={"limit": options["limit"], "max_bytes": options["max_bytes"], "format": options["format"]})
        route = "/api/snapshots"
        if path.get("id"):
            route += "/"+quote(path["id"], safe="")
        if path.get("part"):
            route += "/parts/"+quote(path["part"], safe="")
        return route+"?"+urlencode({"cursor": token})

    def response(self, operation, value, options, path, items, next_offset):
        if operation == "snapshots.list":
            data = {"items": items}
        elif operation == "snapshots.get":
            data = {"snapshot": value["metadata"]["snapshot"], "sections": items}
        else:
            data = items
        stats = coverage([]) | {"selected": value["row_count"], "scanned": value["row_count"]}
        return {"data": data, "coverage": stats, "snapshot_id": value["snapshot_id"],
            "as_of": datetime.fromtimestamp(value["created_at"]/1_000_000, timezone.utc).isoformat(),
            "next": {"page": self.link(operation, value, options, path, next_offset) if next_offset is not None else None, "parts": []},
            "truncated": next_offset is not None}

    def part(self, operation, value, options, path, offset):
        section = self.pages.rows(value["snapshot_id"], limit=1)[0]
        amount = min(options.get("length_chars", 65536), section["unicode_chars"]-offset)
        if amount < 0:
            raise AppError("range_invalid")
        while True:
            content = self.snapshots.read_part(path["id"], path["part"], offset_chars=offset, length_chars=min(1048576, max(1, amount+1)))
            content["text"] = page_text(content["text"], amount, complete=offset+len(content["text"]) == content["total_chars"])
            end = offset+len(content["text"])
            content.update(length_chars=len(content["text"]), truncated=end < content["total_chars"],
                next_offset_chars=end if end < content["total_chars"] else None)
            result = self.response(operation, value, options, path, content, content["next_offset_chars"])
            if len(canonical(result)) <= options["max_bytes"]:
                return result
            if amount <= 1:
                raise AppError("input_too_large", details={"field": "max_bytes"})
            amount //= 2


def register_snapshot_reads(registry, handler):
    text = {"type": "string"}
    base = {"cursor": text, "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        "max_bytes": {"type": "integer", "minimum": 1024, "maximum": 1048576}, "format": {"enum": ["json", "markdown", "html"]}}
    full = snapshot_schema()
    summary = object_schema({key: item for key, item in full["properties"].items() if key != "sections"} | {"section_count": {"type": "integer"}})
    metadata = object_schema({key: item for key, item in full["properties"].items() if key != "sections"})
    rows = [("snapshots.list", "/api/snapshots", {"q": text, "tag": text}, object_schema({"items": {"type": "array", "items": summary}})),
        ("snapshots.get", "/api/snapshots/{id}", {}, object_schema({"snapshot": metadata, "sections": full["properties"]["sections"]})),
        ("snapshots.part", "/api/snapshots/{id}/parts/{part}", {"offset_chars": {"type": "integer", "minimum": 0},
            "length_chars": {"type": "integer", "minimum": 1, "maximum": 1048576}}, object_schema({"text": text,
                "offset_chars": {"type": "integer"}, "length_chars": {"type": "integer"}, "total_chars": {"type": "integer"},
                "truncated": {"type": "boolean"}, "next_offset_chars": {"type": ["integer", "null"]}}))]
    for operation, path, extra, output in rows:
        registry.register(OperationSpec(operation, "GET", path, "Read immutable prompt snapshot metadata or bounded original text.",
            ("TOOL-03", "APP-04"), ("Q-12",), object_schema(base | extra, []), page_schema(output)),
            lambda arguments, op=operation: handler(op, arguments))
