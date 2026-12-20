# feature_ids: APP-04, SEQ-01, SEQ-03, SEQ-04, TOOL-01, NFR-05
"""Durable frozen-query scans use common jobs and resumable bounded batches.

Job parts hold private cache pages, never raw bodies, credentials or headers.
Public Job.result_ref only points at the page set. Each accepted read cursor
still binds its scope, projection, budgets and path to the original snapshot.
"""
import hashlib
import json
from uuid import UUID
from urllib.parse import quote, urlencode

from ccwa.core.errors import AppError
from ccwa.core.scope import PageRequest
from ccwa.query.cursors import canonical
from ccwa.query.filtering import coverage
from ccwa.query.reads import ReadService, restored_scope
from ccwa.store.query_io import query_checkpoints


class TimelineQueries:
    OPERATION = "timeline.query"

    def __init__(self, service, manager):
        self.service, self.manager = service, manager
        manager.register(self.OPERATION, self.run, phases=("scan", "project"), recoverable=True,
            validate_retry=self.valid, auto_resume=True)

    def valid(self, record):
        try:
            self.service.derived.get_snapshot(record["input_snapshot"]["snapshot_id"])
            return True
        except AppError:
            return False

    def should_defer(self, context):
        # Admission is bounded and needs no body/normalized-content reads.
        return len(self.service.raw.catalog.list_locations(limit=33,
            catalog_revision=context["catalog_revision"], resolved_days=context["resolved_days"])) > 32

    def link(self, operation, context, scope, page, extras, path, job_id, number):
        budget = {name: getattr(page, name) for name in ("limit", "max_bytes", "view", "format")}
        token = self.service.cursors.encode(operation, context["snapshot_id"],
            {"offset": 0, "job": job_id, "number": number, "options": extras},
            params={"scope": scope.to_dict(), "options": extras, "path": path},
            expires_at=context["expires_at"]/1_000_000, budget=budget)
        route = "/api/steps" if operation == "steps.list" else "/api/tool-calls" if operation.startswith("tools.") else "/api/sessions"
        if path.get("id"):
            route += "/"+quote(path["id"], safe="")
            if operation in {"sessions.turns", "sessions.timeline"}:
                route += "/"+operation.split(".")[1]
        return route+"?"+urlencode({"cursor": token})

    def read(self, operation, context, scope, page, extras, path, position):
        job_id = position.get("job")
        if job_id is None:
            args = {"operation": operation, "snapshot_id": context["snapshot_id"],
                    "page": page.to_dict(), "extras": extras, "path": path}
            key = str(UUID(hashlib.sha256(canonical(args)).hexdigest()[:32]))
            reservation = self.service.artifacts.idem_begin("shared", self.OPERATION, key, args)
            job = self.manager.submit(reservation, args_safe=args,
                input_snapshot={"snapshot_id": context["snapshot_id"]},
                object_ref={"type": "query", "snapshot_id": context["snapshot_id"]}, unit="steps")
            job_id = job["job_id"]
        else:
            job = self.manager.get(job_id)
            record = self.service.artifacts.get_job(job_id)
            if record["args_safe"]["snapshot_id"] != context["snapshot_id"] or record["args_safe"]["operation"] != operation:
                raise AppError("cursor_mismatch")
        number = position.get("number", 0)
        part = self.service.artifacts.get_job_part(job_id, number*2+1)
        if part and part["state"] == "succeeded":
            saved = json.loads(part["result_ref_json"])
            if saved.get("kind") == "page":
                # A committed page is immutable even while later pages build.
                result = saved["value"]
                result["next"]["page"] = self.link(operation, context, scope, page, extras, path, job_id, number+1) if saved["more"] else None
                if len(canonical(result)) > page.max_bytes:
                    raise AppError("input_too_large", details={"field": "max_bytes", "reason": "job_page_budget"})
                return result
        if job["state"] == "succeeded":
            raise AppError("not_found", details={"reason": "query_page_missing"})
        if job["state"] in {"failed", "cancelled", "interrupted"}:
            code = (job["error"] or {}).get("code", "busy")
            raise AppError(code, details={"job_id": job_id, "state": job["state"]})
        stats = coverage([])
        stats.update(selected=None, complete=False, scanned=job["completed_units"] if job["phase"] == "scan" else 0,
                     reasons=["scan_pending"])
        result = ReadService.envelope({"job": job}, context, stats,
            self.link(operation, context, scope, page, extras, path, job_id, number))
        if len(canonical(result)) > page.max_bytes:
            raise AppError("input_too_large", details={"field": "max_bytes", "reason": "job_page_budget"})
        return result

    @query_checkpoints()
    def run(self, job, args):
        context = self.service.derived.get_snapshot(args["snapshot_id"])
        scope = self.service.route_scope(restored_scope(context["scope"]), args["operation"], args["path"])
        page = PageRequest(**args["page"])
        saved = [json.loads(part["result_ref_json"]) for part in job.parts()
                 if part["state"] == "succeeded" and part["result_ref_json"]]
        scans = [part for part in saved if part.get("kind") == "scan"]
        entries = [entry for part in scans for entry in part["entries"]]
        previous = scans[-1] if scans else None
        before, stats = (previous["before"], previous["stats"]) if previous else (None, coverage([]))
        job.checkpoint("scan", stats["scanned"], unit="steps")
        if previous is None or not previous["finished"]:
            batches = self.service.scan(context, scope, before=before, previous=stats,
                extras=args["extras"], operation=args["operation"])
            while True:
                # Recheck with the batch's readers, then release them before saving.
                with self.service.derived.read_session():
                    current = next(batches, None)
                    if current is None:
                        break
                    self.service.derived.get_snapshot(context["snapshot_id"])
                batch, stats, before, finished = current
                part = {"kind": "scan", "entries": batch, "stats": stats, "before": before, "finished": finished}
                job.save_part(len(scans)*2, hashlib.sha256(canonical({"snapshot": context["snapshot_id"], "number": len(scans)})).hexdigest(), part)
                scans.append(part)
                entries.extend(batch)
                job.checkpoint("scan", stats["scanned"], unit="steps")
        items, project = self.service.prepare(args["operation"], context, scope, args["extras"], args["path"], entries, stats)
        offset, number = 0, 0
        job.checkpoint("project", 0, unit="items")
        while True:
            # A signed job cursor includes the job id and page number. Size the
            # actual outgoing link before committing the slice and its boundary.
            link = self.link(args["operation"], context, scope, page, args["extras"], args["path"], job.job_id, number+1)
            value, next_offset = self.service.page_slice(args["operation"], context, scope, page, args["extras"],
                args["path"], offset, items, project, stats, job_link=link)
            more = value["next"]["page"] is not None
            # The read adapter supplies a new boot-local cursor when loading.
            value["next"]["page"] = None
            job.save_part(number*2+1, hashlib.sha256(canonical({"snapshot": context["snapshot_id"], "page": number})).hexdigest(),
                {"kind": "page", "value": value, "more": more})
            number, offset = number+1, next_offset
            job.checkpoint("project", offset, len(items), unit="items")
            if not more:
                return {"type": "query_pages", "snapshot_id": context["snapshot_id"], "pages": number}
