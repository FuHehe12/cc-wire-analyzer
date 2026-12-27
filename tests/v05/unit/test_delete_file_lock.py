"""A failed first move is different from a crash halfway through deletion."""
from contextlib import contextmanager
from uuid import uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.store import CaptureStore, ExchangeStart
from ccwa.store import maintenance
from ccwa.store.artifacts import ArtifactStore
from ccwa.store.bundle import BundleManager
from ccwa.store.db import opened


def test_move_can_outlast_a_brief_windows_lock_without_retrying_other_errors(tmp_path, monkeypatch):
    original, moved = tmp_path / "day", tmp_path / "staging"
    original.mkdir()
    rename = maintenance.os.rename
    attempts = []

    def busy(source, target):
        attempts.append(source)
        if len(attempts) <= 2:
            exc = PermissionError()
            exc.winerror = 32
            raise exc
        rename(source, target)
    monkeypatch.setattr(maintenance.os, "rename", busy)
    maintenance.move_directory(original, moved)
    assert len(attempts) == 3 and moved.is_dir() and not original.exists()
    with pytest.raises(FileNotFoundError):
        maintenance.move_directory(original, moved)
    assert len(attempts) == 4


@contextmanager
def pending(tmp_path):
    raw = CaptureStore(tmp_path).start()
    try:
        artifacts = ArtifactStore(tmp_path).start()
        manager = BundleManager(raw, artifacts)
        refs = []
        for day in (0, 1):
            step = raw.begin(ExchangeStart("sample", "POST", "/", "https://synthetic.invalid",
                                          started_utc_us=1780185599999999+day*86_400_000_000))
            raw.finish(step)
            refs.append(DayRef(raw.source_id, step.day))
        raw.flush()
        preview = manager.preview_delete(refs)
        body = {"preview_token": preview["preview_token"]}
        reservation = artifacts.idem_begin("ui", "ui.storage.delete", str(uuid4()), body)
        job = artifacts.create_job(reservation)
        artifacts.update_job(job["job_id"], state="running", phase="publish", cancellable=False)
        yield manager, body, job["job_id"], reservation
    finally:
        raw.close()


@pytest.mark.parametrize("failed_move", [1, 2])
def test_occupied_delete_keeps_unmoved_days_or_finishes_only_the_original_partial_job(tmp_path, monkeypatch, failed_move):
    with pending(tmp_path) as (manager, body, job_id, reservation):
        move = maintenance.move_directory
        calls = []

        def busy(original, target):
            calls.append(original)
            if len(calls) == failed_move:
                raise AppError("file_in_use", retryable=True)
            move(original, target)

        with monkeypatch.context() as patch:
            patch.setattr(maintenance, "move_directory", busy)
            with pytest.raises(AppError) as exc:
                manager.confirm_delete(body["preview_token"], job_id=job_id)
        assert exc.value.code == "file_in_use"
        # Mirror the public job worker's failure receipt before a restart.
        failed = manager.artifacts.update_job(job_id, state="failed", error=exc.value.to_dict(job_id)["error"])
        manager.artifacts.complete_job_reservation(job_id, {"state": failed["state"]})
        with pytest.raises(AppError):
            manager.confirm_delete(body["preview_token"])
        if failed_move == 1:
            assert all(day["state"] == "ready" for day in manager.store.catalog.days())
            assert len(manager.store.list_exchanges()) == 2
    restarted = CaptureStore(tmp_path).start()
    try:
        artifacts = ArtifactStore(tmp_path).start()
        actual = artifacts.get_job(job_id)
        replay = artifacts.idem_begin("ui", "ui.storage.delete", reservation.key, body)
        assert replay.state == "replay" and replay.job_id == job_id
        with opened(restarted.catalog.path, readonly=True) as db:
            intent, = db.execute("SELECT state FROM maintenance_intents WHERE job_id=?", (job_id,))
        if failed_move == 1:
            assert len(restarted.list_exchanges()) == 2
            assert actual["state"] == intent[0] == "failed"
            assert actual["error"]["details"]["reason"] == "delete_not_started"
        else:
            assert not restarted.list_exchanges() and intent[0] == "completed"
            assert actual["state"] == "succeeded" and not actual["error"]
            assert replay.response["state"] != "failed"
        assert len(artifacts.list_jobs()) == 1
    finally:
        restarted.close()


def test_old_failed_job_before_any_move_is_not_replayed_on_startup(tmp_path):
    with pending(tmp_path) as (manager, body, job_id, _):
        def interrupted(stage, _):
            if stage == "prepared":
                raise AppError("file_in_use")
        manager.fault_hook = interrupted
        with pytest.raises(AppError):
            manager.confirm_delete(body["preview_token"], job_id=job_id)
        manager.artifacts.update_job(job_id, state="failed", error={"code": "file_in_use"})
    restarted = CaptureStore(tmp_path).start()
    try:
        assert len(restarted.list_exchanges()) == 2
        assert all(day["state"] == "ready" for day in restarted.catalog.days())
        assert ArtifactStore(tmp_path).get_job(job_id)["state"] == "failed"
    finally:
        restarted.close()
