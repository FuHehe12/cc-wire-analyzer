"""Durable scheduling, permission projection, cancellation and external uncertainty."""
import threading
from uuid import uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.core.schema import validate_json
from ccwa.query.job_contracts import job_schema, job_specs
from ccwa.query.jobs import JobManager
from ccwa.store.artifacts import ArtifactStore


def reserve(repository, operation="work.run", principal="ui"):
    return repository.idem_begin(principal, operation, str(uuid4()), {"selection": "synthetic"})


def test_complete_replay_and_public_projection(tmp_path):
    repository = ArtifactStore(tmp_path).start()
    def work(context, arguments):
        context.checkpoint("working", 0, 1)
        context.save_part(0, "inputhash", {"type": "snapshot", "id": "part0"})
        context.checkpoint("published", 1, 1, cancellable=False)
        return {"type": "snapshot", "id": "artifact0"}
    manager = JobManager(repository)
    manager.register("work.run", work, phases=("queued", "working", "published"))
    manager.start()
    try:
        reservation = reserve(repository)
        accepted = manager.submit(reservation, args_safe={"profile_id": "test"})
        assert manager.wait_idle()
        final = manager.get(accepted["job_id"])
        assert final["state"] == "succeeded"
        assert manager.retry(final["job_id"], expected_revision=final["revision"]) == final
        with pytest.raises(AppError) as error:
            manager.retry(final["job_id"], expected_revision=1)
        assert error.value.code == "revision_conflict"
        assert not ({"args_safe", "principal_scope", "owner_token", "idempotency_key"} & final.keys())
        validate_json(job_schema(), final)
        response = {"status": 202, "data": accepted}
        repository.idem_complete(reservation, response)  # HTTP may complete after worker finishes.
        replay = repository.idem_begin("ui", "work.run", reservation.key, {"selection": "synthetic"})
        assert replay.response == response and replay.job_id == accepted["job_id"]
        assert len(job_specs()) == 4
    finally:
        manager.close()


def test_bounded_queue(tmp_path):
    repository = ArtifactStore(tmp_path).start()
    entered, release = threading.Event(), threading.Event()
    def work(context, arguments):
        entered.set()
        assert release.wait(5)
        return {"type": "snapshot", "id": "done"}
    manager = JobManager(repository, max_workers=1, max_queued=1)
    manager.register("work.run", work, phases=("queued",))
    manager.start()
    try:
        manager.submit(reserve(repository))
        assert entered.wait(5)
        manager.submit(reserve(repository))
        with pytest.raises(AppError) as error:
            manager.submit(reserve(repository))
        assert error.value.code == "job_limit"
    finally:
        release.set()
        manager.wait_idle()
        manager.close()


def test_cancel_cooperates_at_checkpoint(tmp_path):
    repository = ArtifactStore(tmp_path).start()
    entered, release = threading.Event(), threading.Event()
    def work(context, arguments):
        context.checkpoint("working", 0)
        entered.set()
        assert release.wait(5)
        context.checkpoint("working", 1)
        return {"type": "snapshot", "id": "must-not-publish"}
    manager = JobManager(repository)
    manager.register("work.run", work, phases=("queued", "working"))
    manager.start()
    try:
        accepted = manager.submit(reserve(repository))
        assert entered.wait(5)
        current = manager.get(accepted["job_id"])
        with pytest.raises(AppError) as error:
            manager.cancel(accepted["job_id"], expected_revision=1)
        assert error.value.code == "revision_conflict"
        manager.cancel(accepted["job_id"], expected_revision=current["revision"])
        release.set()
        assert manager.wait_idle()
        assert manager.get(accepted["job_id"])["state"] == "cancelled"
    finally:
        release.set()
        manager.close()


def test_retry_validates_input_and_keeps_completed_parts(tmp_path):
    repository = ArtifactStore(tmp_path).start()
    allowed = [False]
    attempts = [0]
    def work(context, arguments):
        attempts[0] += 1
        if attempts[0] == 1:
            context.save_part(0, "hash0", {"type": "snapshot", "id": "zero"})
            raise RuntimeError("safe synthetic failure")
        assert context.parts()[0]["state"] == "succeeded"
        context.save_part(1, "hash1", {"type": "snapshot", "id": "one"})
        return {"type": "snapshot", "id": "both"}
    manager = JobManager(repository)
    manager.register("work.run", work, phases=("queued",), recoverable=True, validate_retry=lambda job: allowed[0])
    manager.start()
    try:
        job = manager.submit(reserve(repository))
        assert manager.wait_idle()
        job = manager.get(job["job_id"])
        assert job["state"] == "failed"
        with pytest.raises(AppError) as error:
            manager.retry(job["job_id"], expected_revision=job["revision"])
        assert error.value.code == "revision_conflict"
        allowed[0] = True
        manager.retry(job["job_id"], expected_revision=job["revision"])
        assert manager.wait_idle()
        assert manager.get(job["job_id"])["state"] == "succeeded"
        assert len(repository.list_job_parts(job["job_id"])) == 2
    finally:
        manager.close()


def test_external_unknown_cannot_retry_or_autoresume(tmp_path):
    repository = ArtifactStore(tmp_path).start()
    def work(context, arguments):
        context.save_part(0, "sha", state="running")
        raise OSError("connection lost after send")
    manager = JobManager(repository)
    with pytest.raises(ValueError):
        manager.register("invalid.run", work, phases=("queued",), external=True,
                         recoverable=True, validate_retry=lambda job: True, auto_resume=True)
    manager.register("work.run", work, phases=("queued",), external=True, recoverable=True, validate_retry=lambda job: True)
    manager.start()
    try:
        job = manager.submit(reserve(repository))
        assert manager.wait_idle()
        job = manager.get(job["job_id"])
        assert job["error"]["code"] == "outcome_unknown"
        part = repository.list_job_parts(job["job_id"])[0]
        assert part["state"] == "outcome_unknown" and part["attempts"] == 1
        with pytest.raises(AppError) as error:
            manager.retry(job["job_id"], expected_revision=job["revision"])
        assert error.value.code == "outcome_unknown"
    finally:
        manager.close()


def test_external_model_concurrency_is_one(tmp_path):
    repository = ArtifactStore(tmp_path).start()
    lock, release, entered = threading.Lock(), threading.Event(), threading.Event()
    counts = {"active": 0, "maximum": 0}
    def work(context, arguments):
        with lock:
            counts["active"] += 1
            counts["maximum"] = max(counts["maximum"], counts["active"])
        entered.set()
        assert release.wait(5)
        with lock:
            counts["active"] -= 1
        return {"type": "snapshot", "id": "done"}
    manager = JobManager(repository)
    manager.register("work.run", work, phases=("queued",), external=True)
    manager.start()
    try:
        manager.submit(reserve(repository))
        assert entered.wait(5)
        manager.submit(reserve(repository))
        release.set()
        assert manager.wait_idle()
        assert counts["maximum"] == 1
    finally:
        release.set()
        manager.close()


def test_restart_local_autoresume_and_secret_guard(tmp_path):
    repository = ArtifactStore(tmp_path).start()
    original = repository.create_job(reserve(repository), phase="queued", args_safe={"revision": 1})
    repository = ArtifactStore(tmp_path).start()
    assert repository.get_job(original["job_id"])["state"] == "interrupted"
    manager = JobManager(repository)
    manager.register("work.run", lambda context, args: {"type": "snapshot", "id": "resumed"}, phases=("queued",),
                     recoverable=True, validate_retry=lambda job: job["args_safe"]["revision"] == 1, auto_resume=True)
    manager.start()
    try:
        assert manager.wait_idle()
        assert manager.get(original["job_id"])["state"] == "succeeded"
        with pytest.raises(AppError):
            manager.submit(reserve(repository), args_safe={"draft_override": {"api_key": "synthetic"}})
        with pytest.raises(AppError) as error:
            manager._execute("jobs.get", {"_context": {"principal": "shared", "path": {"id": original["job_id"]}}})
        assert error.value.code == "capability_required"
    finally:
        manager.close()


def test_unfinished_job_not_expired_at_24h(tmp_path):
    clock = [1]
    repository = ArtifactStore(tmp_path, clock_us=lambda: clock[0]).start()
    entered, release = threading.Event(), threading.Event()
    def work(context, args):
        entered.set()
        assert release.wait(5)
        return {"type": "snapshot", "id": "done"}
    manager = JobManager(repository)
    manager.register("work.run", work, phases=("queued",))
    manager.start()
    try:
        reservation = reserve(repository)
        job = manager.submit(reservation)
        assert entered.wait(5)
        clock[0] += 25*3600*1_000_000
        replay = repository.idem_begin("ui", "work.run", reservation.key, {"selection": "synthetic"})
        assert replay.job_id == job["job_id"] and replay.state == "replay"
        release.set()
        assert manager.wait_idle()
        clock[0] += 23*3600*1_000_000
        assert repository.idem_begin("ui", "work.run", reservation.key, {"selection": "synthetic"}).state == "replay"
        clock[0] += 2*3600*1_000_000
        assert repository.idem_begin("ui", "work.run", reservation.key, {"selection": "synthetic"}).state == "owner"
    finally:
        release.set()
        manager.close()
