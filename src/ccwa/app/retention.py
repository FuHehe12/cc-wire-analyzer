# feature_ids: REC-06, APP-02, NFR-07
"""Consume saved retention policy using the same durable deletion jobs as the UI."""
import asyncio
from contextlib import contextmanager
from datetime import datetime
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

from ccwa.core.errors import AppError
from ccwa.store.retention import Retention


class RetentionPolicy:
    def __init__(self, settings, management, *, today=None, monotonic=time.monotonic):
        self.settings, self.management = settings, management
        self.repository = Retention(management.bundles)
        # Day retention follows the capture timezone, not the desktop's zone.
        # Around local midnight these dates can differ by a full calendar day.
        zone = None if management.raw.capture_timezone == "local" else ZoneInfo(management.raw.capture_timezone)
        self.today, self.monotonic = today or (lambda: datetime.now(zone).date()), monotonic
        self.next_check, self.last_job, self.last_error = 0, None, None

    def preview(self, days, revision):
        with self.settings.lock:
            if self.settings.value["revision"] != revision:
                raise AppError("revision_conflict", details={"current": self.settings.view()})
            return self.repository.policy_preview(self.today(), days, revision)

    def validate_save(self, days, revision, token):
        affected = self.repository.expired_days(self.today(), keep_days=days or None)
        if affected:
            if not token:
                raise AppError("revision_conflict", details={"reason": "retention_preview_required", "affected_days": len(affected)})
            self.repository.validate_policy(token, days, revision, affected)

    @contextmanager
    def deletion_guard(self, body):
        if "retention_revision" not in body:
            yield
            return
        # Saving permanent retention and executing a queued cleanup are mutually
        # exclusive. A policy edit invalidates earlier queued automatic work.
        with self.settings.lock:
            if self.settings.value["revision"] != body["retention_revision"] or not self.settings.value["retention"]["retention_days"]:
                raise AppError("revision_conflict", details={"reason": "retention_policy_changed"})
            yield

    def tick(self):
        if self.monotonic() < self.next_check:
            return
        self.next_check = self.monotonic()+60
        jobs = self.management.jobs
        try:
            if self.last_job and jobs.get(self.last_job)["state"] in {"queued", "running"}:
                return
            with self.settings.lock:
                saved = self.settings.view()
                refs = self.repository.expired_days(self.today(), keep_days=saved["retention"]["retention_days"] or None)
                if not refs:
                    self.last_error = None
                    return
                # One day per pass bounds work and lets leases/writers continue.
                # Rotate past a busy day instead of starving every later day.
                previous = jobs.get(self.last_job) if self.last_job else None
                if previous and previous["state"] == "failed":
                    self.last_error = previous["error"]["code"] if previous["error"] else "internal"
                    prior = previous["object_ref"].get("day")
                    refs.sort(key=lambda ref: (ref.day.isoformat() == prior, ref.day))
                preview = self.repository.preview_delete(refs[:1])
                body = {"preview_token": preview["preview_token"], "retention_revision": saved["revision"]}
                reservation = self.management.artifacts.idem_begin("service", "ui.storage.delete", str(uuid4()), body)
                job = jobs.submit(reservation, args_safe=body, object_ref={"type": "retention", **refs[0].to_dict()},
                    settings_revision=saved["revision"], total_units=1)
                self.last_job = job["job_id"]
        except (AppError, OSError) as error:
            self.last_error = error.code if isinstance(error, AppError) else "storage_unavailable"

    async def execute(self, arguments):
        body = arguments["_body"]
        return await asyncio.to_thread(self.preview, body["retention_days"], body["expected_revision"])
