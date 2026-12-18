# feature_ids: REC-06, REC-04, APP-04
"""On-demand disposable rebuilds use the common bounded, resumable job pool."""
import hashlib
import threading
import time
from collections import OrderedDict
from uuid import UUID

from ccwa.core.errors import AppError, ErrorAction
from ccwa.core.ids import DayRef
from ccwa.query.cursors import canonical


class CacheJobs:
    OPERATION = "cache.rebuild"

    def __init__(self, workers, jobs, *, cache_days=lambda: 7):
        self.workers, self.jobs, self.cache_days = workers, jobs, cache_days
        self.cache = workers.derived.cache
        self.lock = threading.Lock()
        self.active = OrderedDict()
        self.next_check = 0.0
        self.eviction_after = None
        if jobs:
            jobs.register(self.OPERATION, self.run, phases=("process", "publish"), recoverable=True,
                validate_retry=self.valid, auto_resume=True)
            workers.derived.before_freeze = self.ensure

    def valid(self, record):
        ready = {(row["source_id"], row["day"]) for row in self.workers.raw.get_days() if row["state"] == "ready"}
        return all((r["source_id"], r["day"]) in ready for r in record["args_safe"]["days"])

    def run(self, job, args):
        return self.workers.rebuild([DayRef(r["source_id"], r["day"]) for r in args["days"]], job,
            timeline=args["timeline"])

    def ensure(self, scope, operation, ordering, days):
        if not days or operation in {"sources.list", "sources.dates"} or (operation == "steps.raw" and not scope.get("thread_id")):
            return
        timeline = ordering == "timeline_stable" or operation.startswith(("sessions.", "tools.", "threads.")) or any(
            scope.get(key) for key in ("session", "exclude_session", "client_session_id", "thread_id", "kind"))
        states = self.cache.states()
        sources = {str(day.source_id) for day in days}
        if timeline:
            days = [DayRef(r["source_id"], r["day"]) for r in self.workers.raw.get_days()
                    if r["state"] == "ready" and r["source_id"] in sources]
        cold = [day for day in days if states.get((str(day.source_id), day.day.isoformat()), {}).get("state") in {"cold", "evicting"}]
        if any(states[str(day.source_id), day.day.isoformat()]["state"] == "evicting" for day in cold):
            raise AppError("day_busy", details={"reason": "cache_eviction"})
        needs_timeline = timeline and not self.cache.timeline_ready(sources)
        if not cold and not needs_timeline:
            return
        # Protocol reads heat selected days. Timeline requires source history:
        # source identity is an association boundary; the selected date is not.
        selected = days if timeline else cold
        args = {"days": [day.to_dict() for day in selected], "timeline": timeline}
        key = hashlib.sha256(canonical(args)).hexdigest()
        with self.lock:
            job = self.jobs.get(self.active[key]) if key in self.active else None
            if job is None or job["state"] not in {"queued", "running"}:
                request = args | {"catalog_revision": self.workers.raw.catalog.revision}
                idem = str(UUID(hashlib.sha256(canonical(request)).hexdigest()[:32]))
                reservation = self.workers.derived.artifacts.idem_begin("shared", self.OPERATION, idem, request)
                job = self.jobs.submit(reservation, args_safe=args, object_ref={"type": "cache"}, unit="items")
                self.active[key] = job["job_id"]
                if len(self.active) > 128:
                    self.active.popitem(last=False)
        raise AppError("busy", retryable=True, details={"reason": "cache_rebuilding", "state": job["state"],
            "job_id": job["job_id"], "required_capabilities": ["timeline" if timeline else "protocol"]},
            action=ErrorAction("inspect_job", {"job_id": job["job_id"]}))

    def tick(self):
        """Caller holds publication lock; skip busy days, evict at most one."""
        if time.monotonic() < self.next_check:
            return
        self.next_check = time.monotonic()+60
        self.cache.recover(self.workers.raw)
        self.cache.prune_members()
        self.cache.reclaim_replaced(self.workers.raw)
        keep = self.cache_days()
        candidates = self.cache.candidates(keep, after=self.eviction_after)
        if not candidates:
            self.eviction_after = None
            candidates = self.cache.candidates(keep)
        states = self.cache.states() if candidates else {}
        for day in candidates:
            source, date = str(day.source_id), day.day.isoformat()
            self.eviction_after = (states[source, date]["last_accessed_at"], source, date)
            try:
                if self.cache.evict(self.workers.raw, day, keep_days=keep):
                    self.workers.completed.pop((str(day.source_id), day.day.isoformat()), None)
                    self.workers.changed()
                    break
            except AppError as error:
                if error.code not in {"day_busy", "recording_active", "file_in_use"}:
                    raise
