"""Reservations survive process replacement; replays precede current-state checks."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.store.artifacts import ArtifactStore


def test_concurrent_single_owner_and_durable_replay(tmp_path):
    store = ArtifactStore(tmp_path).start()
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store.idem_begin("shared", "recording.start", key, {"expected_revision": 1}), range(8)))
    owners = [result for result in results if result.state == "owner"]
    assert len(owners) == 1
    assert sum(result.state == "in_progress" for result in results) == 7
    store.idem_complete(owners[0], {"state": "recording", "revision": 2})
    restarted = ArtifactStore(tmp_path).start()
    assert restarted.idem_begin("shared", "recording.start", key, {"expected_revision": 1}).response["revision"] == 2
    with pytest.raises(AppError) as exc:
        restarted.idem_begin("shared", "recording.start", key, {"expected_revision": 2})
    assert exc.value.code == "idempotency_conflict"


def test_unknown_is_never_expired_and_complete_has_24h(tmp_path):
    now = [1]
    store = ArtifactStore(tmp_path, clock_us=lambda: now[0]).start()
    unknown, complete = str(uuid4()), str(uuid4())
    first = store.idem_begin("ui", "delete", unknown, {})
    store.idem_unknown(first)
    second = store.idem_begin("ui", "update", complete, {})
    store.idem_complete(second, {"ok": True})
    now[0] += 24*3600*1_000_000
    assert store.idem_begin("ui", "delete", unknown, {}).state == "outcome_unknown"
    assert store.idem_begin("ui", "update", complete, {}).state == "owner"


def test_jobs_atomic_attach_cas_progress_and_restart(tmp_path):
    store = ArtifactStore(tmp_path).start()
    key = str(uuid4())
    reservation = store.idem_begin("ui", "bundle.export", key, {"days": ["2026-09-27"]})
    job = store.create_job(reservation, total_units=10)
    assert store.idem_begin("ui", "bundle.export", key, {"days": ["2026-09-27"]}).job_id == job["job_id"]
    job = store.update_job(job["job_id"], state="running", completed_units=2, expected_revision=1)
    with pytest.raises(AppError):
        store.update_job(job["job_id"], completed_units=1)
    with pytest.raises(AppError) as exc:
        store.update_job(job["job_id"], completed_units=3, expected_revision=1)
    assert exc.value.code == "revision_conflict"
    store.put_job_part(job["job_id"], 0, "sha", state="running")
    store.put_job_part(job["job_id"], 0, "sha", state="succeeded", result_ref={"artifact": "part0"})
    restarted = ArtifactStore(tmp_path).start()
    assert restarted.get_job(job["job_id"])["state"] == "interrupted"
    assert restarted.list_job_parts(job["job_id"])[0]["attempts"] == 1
    assert restarted.idem_begin("ui", "bundle.export", key, {"days": ["2026-09-27"]}).state == "replay"
