# feature_ids: TOOL-02, TOOL-06, NFR-07
"""UI model result pages expose status and hash-bound text references."""
import asyncio
from urllib.parse import urlencode

from ccwa.core.errors import AppError
from ccwa.query.cursors import Cursors, canonical
from ccwa.store.query_pages import QueryPages


class ModelReads:
    def __init__(self, results):
        self.results, self.pages, self.cursors = results, QueryPages(results.artifacts), Cursors()

    def start(self):
        self.pages.start()
        return self

    async def execute(self, operation, arguments):
        return await asyncio.to_thread(self.read, operation, arguments)

    def read(self, operation, arguments):
        args = dict(arguments)
        path = args.pop("_context")["path"]
        job = self.results.artifacts.get_job(path["id"])
        if job["principal_scope"] != "ui" or job["operation_id"] not in {"ui.model.test", "ui.translate", "ui.explain"}:
            raise AppError("not_found")
        if operation == "ui.model.result.part":
            try:
                part = int(path["part"])
            except ValueError:
                raise AppError("bad_parameter", details={"field": "part"}) from None
            if part < 0:
                raise AppError("bad_parameter", details={"field": "part"})
            return self.results.content(path["id"], part, args["sha256"], args.get("offset_chars", 0), args.get("length_chars", 16384))
        token = args.pop("cursor", None)
        if token:
            cursor = self.cursors.decode(token, operation)
            value = self.pages.get(cursor["s"])
            options = value["metadata"]["options"]
            if value["metadata"]["job_id"] != path["id"] or any(options.get(key) != item for key, item in args.items()):
                raise AppError("cursor_mismatch")
            self.cursors.verify(cursor, options, cursor["b"])
            offset = cursor["p"]["offset"]
        else:
            options = {"limit": 50, "max_bytes": 65536, **args}
            metadata = {"job_id": path["id"], "result": self.results.metadata(path["id"]), "options": options}
            value = self.pages.get(self.pages.create(metadata, self.results.outlines(path["id"])))
            offset = 0
        rows = self.pages.rows(value["snapshot_id"], offset=offset, limit=options["limit"]+1)
        selected = []
        for row in rows[:options["limit"]]:
            row["read_link"] = (f"/api/ui/model/results/{path['id']}/parts/{row['part_no']}?"+
                urlencode({"sha256": row["output_hash"]})) if row["output_hash"] else None
            candidate = self.page(value, options, selected+[row], offset+len(selected)+1)
            if len(canonical(candidate)) > options["max_bytes"]:
                break
            selected.append(row)
        if rows and not selected:
            raise AppError("input_too_large", details={"field": "max_bytes"})
        return self.page(value, options, selected, offset+len(selected) if len(rows)>len(selected) else None)

    def page(self, value, options, rows, next_offset):
        link = None
        if next_offset is not None:
            token = self.cursors.encode("ui.model.results", value["snapshot_id"], {"offset": next_offset}, params=options,
                expires_at=value["expires_at"]/1e6, budget=options)
            link = f"/api/ui/model/results/{value['metadata']['job_id']}?"+urlencode({"cursor": token})
        return {"result": value["metadata"]["result"], "segments": rows, "snapshot_id": value["snapshot_id"],
            "next": link, "truncated": next_offset is not None}
