# feature_ids: APP-04, TOOL-02, TOOL-06, NFR-07
"""Bounded common worker pool. Repositories own persistence, domains own effects."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import inspect
import threading
import time

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.schema import dumps, freeze_json

PUBLIC_JOB_FIELDS = ("job_id", "operation_id", "object_ref", "input_revision", "input_digest", "settings_revision",
                     "created_at", "updated_at", "state", "phase", "completed_units", "total_units", "unit",
                     "cancellable", "result_ref", "error", "revision")


def public_job(record):
    return {field: record[field] for field in PUBLIC_JOB_FIELDS}


class JobCancelled(Exception):
    pass


class JobInterrupted(Exception):
    pass


@dataclass(frozen=True)
class JobDefinition:
    operation: str
    handler: object
    phases: tuple[str, ...]
    external: bool
    recoverable: bool
    validate_retry: object
    auto_resume: bool


class JobContext:
    def __init__(self, manager, record):
        self._manager = manager
        self.job_id = record["job_id"]
        self.operation_id = record["operation_id"]
        self.idempotency_key = record["idempotency_key"]
        self.object_ref = freeze_json(record["object_ref"])
        self.input_snapshot = freeze_json(record["input_snapshot"])
        self.transient = freeze_json(manager._transient.get(self.job_id, {}))

    def is_cancelled(self):
        return self._manager.artifacts.get_job(self.job_id)["cancel_requested"]

    def is_interrupted(self):
        return self._manager._stopping

    def checkpoint(self, phase, completed_units, total_units=None, unit=None, cancellable=True):
        definition = self._manager._definitions[self.operation_id]
        if phase not in definition.phases:
            raise bad_parameter("phase", "unregistered_job_phase")
        current = self._manager.artifacts.get_job(self.job_id)
        if unit is not None and unit != current["unit"] and phase == current["phase"]:
            raise bad_parameter("unit", "job_unit_changed")
        if current["cancel_requested"] and current["cancellable"]:
            raise JobCancelled()
        if self._manager._stopping and current["cancellable"]:
            raise JobInterrupted()
        # CAS prevents a cancellation racing this checkpoint from being overwritten.
        try:
            return public_job(self._manager.artifacts.update_job(self.job_id, expected_revision=current["revision"],
                phase=phase, completed_units=completed_units, total_units=total_units, cancellable=cancellable, unit=unit))
        except AppError as error:
            if error.code == "revision_conflict" and self.is_cancelled():
                raise JobCancelled() from None
            raise

    def save_part(self, part_no, input_hash, result_ref=None, state="succeeded"):
        self._manager.artifacts.put_job_part(self.job_id, part_no, input_hash, state=state, result_ref=result_ref)

    def parts(self):
        return self._manager.artifacts.list_job_parts(self.job_id)


class JobManager:
    def __init__(self, artifacts, *, max_workers=2, max_queued=32):
        if type(max_workers) is not int or not 1 <= max_workers <= 2 or type(max_queued) is not int or max_queued < 1:
            raise ValueError("Invalid worker capacity")
        self.artifacts = artifacts
        self.max_workers, self.max_queued = max_workers, max_queued
        self._definitions = {}
        self._queue = deque()
        self._enqueued = set()
        self._active = set()
        self._condition = threading.Condition()
        self._external_slot = threading.Semaphore(1)
        self._threads = []
        self._stopping = False
        self._started = False
        self._errors = []
        self._transient = {}

    def register(self, operation, handler, *, phases, external=False, recoverable=False, validate_retry=None, auto_resume=False):
        if self._started or operation in self._definitions or not callable(handler) or not phases or len(set(phases)) != len(phases):
            raise ValueError("Invalid or late job registration")
        if recoverable and not callable(validate_retry):
            raise ValueError("Resumable jobs need an input/settings validator")
        if auto_resume and (external or not recoverable):
            raise ValueError("Automatic resume is limited to verified local work")
        self._definitions[operation] = JobDefinition(operation, handler, tuple(phases), external, recoverable, validate_retry, auto_resume)

    def start(self):
        with self._condition:
            if self._started:
                return self
            self._started, self._stopping = True, False
            self._threads = [threading.Thread(target=self._worker, name=f"ccwa-job-{index}", daemon=True) for index in range(self.max_workers)]
            for thread in self._threads:
                thread.start()
        for record in self.artifacts.list_jobs(limit=1000):
            definition = self._definitions.get(record["operation_id"])
            if definition and definition.auto_resume and record["state"] == "interrupted":
                try:
                    self.retry(record["job_id"], expected_revision=record["revision"])
                except AppError as error:
                    self._record_error(error.code)
        return self

    def _record_error(self, code):
        with self._condition:
            self._errors.append(code)
            del self._errors[:-32]

    def submit(self, reservation, *, args_safe=None, input_snapshot=None, object_ref=None, input_revision=None,
               settings_revision=None, control_session_id=None, unit="items", total_units=None, transient=None):
        if reservation.job_id:
            return self.get(reservation.job_id)
        if reservation.state != "owner":
            raise AppError("outcome_unknown" if reservation.state == "outcome_unknown" else "busy")
        definition = self._definitions.get(reservation.operation)
        if definition is None:
            raise AppError("capability_unavailable", details={"operation": reservation.operation})
        self._safe_args(args_safe or {})
        if transient is not None:
            if len(dumps(transient).encode("utf-8")) > 65536:
                raise AppError("input_too_large")
            input_snapshot = dict(input_snapshot or {}) | {"transient_required": True}
        with self._condition:
            self._capacity()
            record = self.artifacts.create_job(reservation, object_ref=object_ref, phase=definition.phases[0], unit=unit,
                total_units=total_units, args_safe=args_safe, input_snapshot=input_snapshot, input_revision=input_revision,
                settings_revision=settings_revision, control_session_id=control_session_id)
            result = public_job(record)
            # Save the same accepted Job before a worker can finish it.
            self.artifacts.idem_complete(reservation, {"status": 202, "data": result})
            if transient is not None:
                self._transient[record["job_id"]] = transient
            self._enqueue(record["job_id"])
            return result

    @staticmethod
    def _safe_args(value):
        if len(dumps(value).encode("utf-8")) > 1024*1024:
            raise AppError("input_too_large")
        stack = [value]
        secrets = {"api_key", "authorization", "password", "token", "ui_token", "draft_override", "secret"}
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if {key.lower() for key in item} & secrets:
                    raise bad_parameter("args_safe", "secret_material_not_persistable")
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)

    def _capacity(self):
        if not self._started or self._stopping:
            raise AppError("busy")
        if len(self._queue) >= self.max_queued:
            raise AppError("job_limit", retryable=True)

    def _enqueue(self, job_id):
        if job_id not in self._enqueued and job_id not in self._active:
            self._queue.append(job_id)
            self._enqueued.add(job_id)
            self._condition.notify()

    def get(self, job_id):
        return public_job(self.artifacts.get_job(job_id))

    def list_ui(self, *, limit=100):
        return [public_job(record) for record in self.artifacts.list_jobs(principal="ui", limit=limit)]

    def cancel(self, job_id, *, expected_revision=None):
        if expected_revision is None:
            expected_revision = self.artifacts.get_job(job_id)["revision"]
        record = self.artifacts.cancel_job(job_id, expected_revision=expected_revision)
        if record["state"] == "cancelled":
            self.artifacts.complete_job_reservation(job_id, public_job(record))
        return public_job(record)

    def retry(self, job_id, *, expected_revision):
        with self._condition:
            current = self.artifacts.get_job(job_id)
            if current["state"] == "succeeded":
                # Artifact mutations commit their result and idempotency state
                # in the same SQLite transaction as the copied/deleted content.
                return
            if current["revision"] != expected_revision:
                raise AppError("revision_conflict")
            if current["state"] == "succeeded":
                return public_job(current)
            definition = self._definitions.get(current["operation_id"])
            if definition is None or not definition.recoverable or current["state"] not in ("failed", "interrupted", "cancelled"):
                raise AppError("capability_unavailable", details={"reason": "job_not_resumable"})
            if current["input_snapshot"].get("transient_required"):
                raise AppError("capability_unavailable", details={"reason": "transient_input_lost"})
            if (current["error"] or {}).get("code") == "outcome_unknown" or any(part["state"] == "outcome_unknown" for part in self.artifacts.list_job_parts(job_id)):
                raise AppError("outcome_unknown")
            if definition.validate_retry(current) is not True:
                raise AppError("revision_conflict", details={"reason": "job_input_changed"})
            self._capacity()
            if job_id in self._active:
                raise AppError("busy", retryable=True)
            record = self.artifacts.update_job(job_id, expected_revision=expected_revision, state="queued", cancellable=True)
            self._enqueue(job_id)
            return public_job(record)

    def _worker(self):
        while True:
            with self._condition:
                while not self._queue and not self._stopping:
                    self._condition.wait()
                if self._stopping:
                    return
                job_id = self._queue.popleft()
                self._enqueued.remove(job_id)
                self._active.add(job_id)
            try:
                self._run(job_id)
            except Exception as error:
                self._record_error(error.code if isinstance(error, AppError) else type(error).__name__)
            finally:
                with self._condition:
                    self._active.discard(job_id)
                    self._transient.pop(job_id, None)
                    self._condition.notify_all()

    def _run(self, job_id):
        record = self.artifacts.get_job(job_id)
        if record["state"] != "queued":
            return
        definition = self._definitions[record["operation_id"]]
        slot = False
        try:
            if definition.external:
                while not self._external_slot.acquire(timeout=.1):
                    if self._stopping:
                        raise JobInterrupted()
                slot = True
            if self._stopping:
                raise JobInterrupted()
            record = self.artifacts.get_job(job_id)
            if record["state"] != "queued":
                return
            record = self.artifacts.update_job(job_id, expected_revision=record["revision"], state="running")
            result = definition.handler(JobContext(self, record), record["args_safe"])
            if inspect.isawaitable(result):
                import asyncio
                result = asyncio.run(result)
            if result is None:
                raise AppError("internal", details={"reason": "job_missing_result_reference"})
            current = self.artifacts.get_job(job_id)
            if current["cancel_requested"] and current["cancellable"]:
                raise JobCancelled()
            try:
                final = self.artifacts.update_job(job_id, expected_revision=current["revision"], state="succeeded", result_ref=result, cancellable=False)
            except AppError as error:
                if error.code == "revision_conflict" and self.artifacts.get_job(job_id)["cancel_requested"]:
                    raise JobCancelled() from None
                raise
            self.artifacts.complete_job_reservation(job_id, public_job(final))
        except JobCancelled:
            final = self.artifacts.update_job(job_id, state="cancelled", cancellable=False)
            self.artifacts.complete_job_reservation(job_id, public_job(final))
        except JobInterrupted:
            self.artifacts.update_job(job_id, state="interrupted", cancellable=False)
        except Exception as error:
            if isinstance(error, AppError):
                public = error.to_dict(job_id)["error"]
            else:
                public = AppError("outcome_unknown" if definition.external else "internal").to_dict(job_id)["error"]
            if public["code"] == "outcome_unknown":
                for part in self.artifacts.list_job_parts(job_id):
                    if part["state"] == "running":
                        self.artifacts.put_job_part(job_id, part["part_no"], part["input_hash"], state="outcome_unknown")
            final = self.artifacts.update_job(job_id, state="failed", error=public, cancellable=False)
            self.artifacts.complete_job_reservation(job_id, public_job(final))
        finally:
            if slot:
                self._external_slot.release()

    def wait_idle(self, timeout=10):
        deadline = time.monotonic()+timeout
        with self._condition:
            while self._queue or self._active:
                remaining = deadline-time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
        return True

    def close(self, timeout=10):
        with self._condition:
            self._stopping = True
            for job_id in self._queue:
                record = self.artifacts.get_job(job_id)
                if record["state"] == "queued":
                    self.artifacts.update_job(job_id, state="interrupted", cancellable=False)
            self._queue.clear()
            self._enqueued.clear()
            for job_id in tuple(self._transient):
                if job_id not in self._active:
                    self._transient.pop(job_id, None)
            self._condition.notify_all()
        deadline = time.monotonic()+timeout
        for thread in self._threads:
            thread.join(max(0, deadline-time.monotonic()))
        if any(thread.is_alive() for thread in self._threads):
            raise AppError("busy", details={"reason": "job_shutdown_timeout"})
        self._started = False

    async def execute(self, operation, arguments):
        import asyncio
        return await asyncio.to_thread(self._execute, operation, arguments)

    def _execute(self, operation, arguments):
        context = arguments["_context"]
        if operation == "ui.jobs.list":
            values = self.list_ui(limit=int(arguments.get("limit", 100)))
            return [value for value in values if (not arguments.get("state") or value["state"] == arguments["state"])
                    and (not arguments.get("operation_id") or value["operation_id"] == arguments["operation_id"])]
        job_id = context["path"]["id"]
        record = self.artifacts.get_job(job_id)
        if context["principal"] != "ui" and record["principal_scope"] != "shared":
            raise AppError("capability_required")
        if operation == "jobs.get":
            return public_job(record)
        if context["principal"] != "ui":
            raise AppError("capability_required")
        if operation == "ui.jobs.cancel":
            return self.cancel(job_id)
        if operation == "ui.jobs.retry":
            return self.retry(job_id, expected_revision=arguments["_body"]["expected_revision"])
        raise AppError("unknown_operation")
