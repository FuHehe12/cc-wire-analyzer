# feature_ids: REC-07, REC-08, TOOL-03, APP-02, NFR-07
"""Compose registered storage operations; storage owns files and transactions."""
import asyncio
from contextlib import nullcontext

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import DayRef
from ccwa.query.projections import part_index
from ccwa.store.bundle import BundleManager
from ccwa.store.prompt_snapshots import PromptSnapshots
from ccwa.store.snapshot_bundle import SnapshotBundles
from ccwa.store.transfers import Transfers


class ManagementService:
    def __init__(self, raw, derived, artifacts, jobs, reads, *, rebuild=None, validate_rebuild=None):
        self.raw, self.derived, self.artifacts, self.jobs, self.reads = raw, derived, artifacts, jobs, reads
        self.bundles = BundleManager(raw, artifacts)
        self.snapshots = PromptSnapshots(artifacts)
        self.snapshot_bundles = SnapshotBundles(self.snapshots)
        self.transfers = Transfers(artifacts)
        self.rebuild = rebuild
        self.validate_rebuild = validate_rebuild
        self.operations = set()
        self.delete_guard = lambda body: nullcontext()

    def start(self):
        self.snapshots.start()
        self.transfers.start()
        self.bundles.recover()
        operations = ("ui.storage.export", "ui.storage.import.preview", "ui.storage.import", "ui.storage.delete",
            "ui.snapshots.export", "ui.snapshots.import.preview", "ui.snapshots.import", "ui.snapshots.delete")
        for operation in operations:
            self.operations.add(operation)
            self.jobs.register(operation, self.run_job, phases=("validate", "process", "publish"),
                recoverable=False)
        if self.rebuild:
            self.operations.add("ui.storage.rebuild")
            self.jobs.register("ui.storage.rebuild", self.run_job, phases=("validate", "process", "publish"),
                recoverable=True, auto_resume=True, validate_retry=self.validate_rebuild)
        return self

    @staticmethod
    def days(body):
        return [DayRef(body["source_id"], value) for value in body["dates"]]

    async def execute(self, operation, arguments):
        return await asyncio.to_thread(self.apply, operation, arguments)

    def apply(self, operation, arguments):
        if operation == "ui.annotation.get":
            step_id = arguments["_context"]["path"]["id"]
            self.raw.get_exchange(step_id)
            return self.artifacts.get_annotation(step_id)
        body, context = arguments["_body"], arguments["_context"]
        reservation = context["reservation"]
        if operation == "ui.annotation.save":
            step_id = context["path"]["id"]
            self.raw.get_exchange(step_id)
            return self.artifacts.save_annotation(step_id, **body, reservation=reservation)
        if operation == "ui.snapshots.create":
            return self.create_snapshot(body, reservation)
        if operation == "ui.snapshots.update":
            return self.snapshots.update(context["path"]["id"], **body, reservation=reservation)
        if operation == "ui.snapshots.delete.preview":
            return self.snapshots.preview_delete(body["ids"])
        if operation == "ui.storage.delete.preview":
            return self.bundles.preview_delete(self.days(body))
        if operation not in self.operations:
            raise AppError("unknown_operation")
        reference = ({"type": "upload", "id": body["upload_id"]} if "upload_id" in body else
            {"type": "selection", "refs": self.days_as_dict(body)} if "dates" in body else
            {"type": "selection", "refs": [{"type": "snapshot", "id": sid} for sid in body["ids"]]} if "ids" in body else
            {"type": "preview", "id": body["preview_token"]})
        return self.jobs.submit(reservation, args_safe=body, object_ref=reference,
            control_session_id=context.get("owner"), total_units=None)

    def days_as_dict(self, body):
        return [day.to_dict() for day in self.days(body)]

    def create_snapshot(self, body, reservation):
        arguments = {"_context": {"path": {"id": body["step_id"]}}}
        context, _, _, _, _, _ = self.reads.context("steps.get", arguments)
        try:
            record = self.raw.project_at(body["step_id"], context)
            normalized, generation = self.reads.normalized(record, context)
            if normalized is None:
                raise AppError("busy", details={"reason": "parsing_pending"})
            available = {(item["ref"]["part_id"], item["ref"]["field"]): item for item in part_index(normalized)}
            selected, sections = {}, []
            for ordinal, wanted in enumerate(body["parts"]):
                item = available.get((wanted["part_id"], wanted["field"]))
                if item is None:
                    raise bad_parameter("parts", "part_not_found")
                ref, part = item["ref"], item["part"]
                if ref["unicode_chars"] is None:
                    raise bad_parameter("parts", "text_parts_required")
                section = {"section_id": str(ordinal), "part_id": ref["part_id"], "field": ref["field"],
                    "kind": part["kind"], "source_refs": part["source_refs"], "content_hash": ref["content_hash"],
                    "utf8_bytes": ref["utf8_bytes"], "unicode_chars": ref["unicode_chars"]}
                sections.append(section)
                selected[str(ordinal)] = ref
            day = DayRef(record["source_id"], record["day"])
            def content(section):
                ref = selected[section["section_id"]]
                for offset in range(0, ref["unicode_chars"], 16384):
                    yield self.derived.read_content(day, ref["read_ref"], generation, offset,
                        min(16384, ref["unicode_chars"]-offset))["text"].encode("utf-8")
            return self.snapshots.create(**{name: body[name] for name in ("name", "note", "tags")},
                source_step_id=body["step_id"], source_ref=day.to_dict(), sections=sections, content=content,
                provenance={"snapshot_id": context["snapshot_id"]}, reservation=reservation)
        finally:
            self.derived.release_snapshot(context["snapshot_id"])

    def run_job(self, context, body):
        operation = context.operation_id
        context.checkpoint("validate", 0)
        snapshot = operation.startswith("ui.snapshots.")
        manager = self.snapshot_bundles if snapshot else self.bundles
        if operation.endswith("import.preview"):
            source = self.transfers.upload(body["upload_id"])
            context.checkpoint("process", 0)
            preview = manager.preview(source)
            context.checkpoint("publish", 1, 1)
            return {"kind": "snapshot_import_preview" if snapshot else "storage_import_preview", "preview": preview}
        if operation.endswith(".export"):
            sid, target = self.transfers.allocate_download()
            context.checkpoint("process", 0)
            manager.export(body["ids"] if snapshot else self.days(body), target)
            context.checkpoint("publish", 1, 1)
            return {"kind": "download", **self.transfers.publish_download(sid,
                filename="prompt-snapshots.ccwasnap" if snapshot else "recordings.ccwa")}
        if operation == "ui.storage.rebuild" and self.rebuild:
            return self.rebuild(self.days(body), context)
        context.checkpoint("publish", 0, 1, cancellable=False)
        if operation.endswith(".import"):
            return manager.confirm(body["preview_token"], job_id=context.job_id)
        if operation.endswith(".delete"):
            if snapshot:
                return self.snapshots.delete(body["preview_token"], job_id=context.job_id)
            with self.delete_guard(body):
                return self.bundles.confirm_delete(body["preview_token"], job_id=context.job_id, automatic="retention_revision" in body)
        raise AppError("unknown_operation")
