"""Live recovery without a service restart."""
import errno
import sqlite3
import time

import pytest

from ccwa.store import CaptureStore, ExchangeStart


@pytest.mark.parametrize("phase", ["begin", "body", "finish"])
@pytest.mark.parametrize("failure,reason", [
    (OSError(errno.ENOSPC, "synthetic"), "disk_full"),
    (PermissionError(errno.EACCES, "synthetic"), "permission_denied"),
    (sqlite3.OperationalError("database is locked"), "database_busy"),
])
def test_live_failure_retains_partial_placeholder_and_recovers_health(tmp_path, phase, failure, reason):
    broken = False
    def fault(stage, value):
        if stage == "before_raw_commit" and broken:
            raise failure
    store = CaptureStore(tmp_path, fault_hook=fault).start()
    try:
        broken = phase == "begin"
        handle = store.begin(ExchangeStart("line", "POST", "/v1/messages", "https://synthetic.invalid"))
        assert store.flush()
        broken = phase == "body" or broken
        store.append(handle, "response", b"observed bytes")
        assert store.flush()
        broken = True
        store.finish(handle, status_code=200)
        assert store.flush()
        assert store.health()["last_error"] == reason
        broken = False
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and store.health()["last_error"]:
            time.sleep(.02)
        assert store.health()["last_error"] is None
        assert store.health()["degraded"] is False
        record = store.get_exchange(handle.step_id)
        assert record["capture_state"] == "partial"
        assert record["body"]["response"]["observed_end"] == len(b"observed bytes")
        assert record["body"]["response"]["gaps"][0]["reason"] == reason
        assert store.health()["failed_count"] > 0  # Historical counter is not current health.
        good = store.begin(ExchangeStart("line", "POST", "/v1/messages", "https://synthetic.invalid"))
        store.append(good, "response", b"new bytes"); store.finish(good); assert store.flush()
        assert store.read_raw(good.step_id, "response").bytes == b"new bytes"
        assert store.get_exchange(good.step_id)["capture_state"] == "complete"
    finally:
        store.close()


def test_real_sqlite_writer_lock_recovers_without_blocking_producer(tmp_path):
    store = CaptureStore(tmp_path).start()
    lock = None
    try:
        handle = store.begin(ExchangeStart("line", "POST", "/v1/messages", "https://synthetic.invalid"))
        assert store.flush()
        lock = sqlite3.connect(tmp_path/"local"/handle.day/"raw.sqlite")
        lock.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        store.append(handle, "response", b"data"); store.finish(handle)
        assert time.monotonic()-started < .1
        assert store.flush()
        assert store.health()["last_error"] == "database_busy"
        lock.rollback(); lock.close(); lock = None
        deadline = time.monotonic()+3
        while time.monotonic()<deadline and store.health()["last_error"]:
            time.sleep(.02)
        assert store.health()["last_error"] is None
        assert store.get_exchange(handle.step_id)["capture_state"] == "partial"
    finally:
        if lock:
            lock.close()
        store.close()


def test_failure_after_commit_does_not_duplicate_facts_during_recovery(tmp_path):
    armed = True
    def fault(stage, value):
        nonlocal armed
        if stage == "after_raw_commit" and armed:
            armed = False
            raise OSError(errno.ENOSPC, "synthetic")
    store = CaptureStore(tmp_path, fault_hook=fault).start()
    try:
        handle = store.begin(ExchangeStart("line", "POST", "/v1/messages", "https://synthetic.invalid"))
        store.append(handle, "response", b"saved"); store.finish(handle); assert store.flush()
        deadline = time.monotonic()+3
        while time.monotonic()<deadline and store.health()["last_error"]:
            time.sleep(.02)
        assert store.health()["last_error"] is None
        record = store.get_exchange(handle.step_id)
        assert record["capture_state"] == "complete"
        assert len([e for e in record["events"] if e["kind"] == "exchange_end"]) == 1
    finally:
        store.close()

@pytest.mark.parametrize("failure_phase", ["begin", "finish"])
def test_delete_day_cancels_failed_write_recovery_without_reopening(tmp_path, monkeypatch, failure_phase):
    import threading
    from ccwa.core.ids import DayRef
    from ccwa.store.artifacts import ArtifactStore
    from ccwa.store.bundle import BundleManager
    from ccwa.store.maintenance import Maintenance

    broken = False
    prepared, retried = threading.Event(), threading.Event()
    def fault(stage, value):
        if stage == "before_raw_commit" and broken:
            raise OSError(errno.ENOSPC, "synthetic disk full")
    store = CaptureStore(tmp_path, fault_hook=fault).start()
    try:
        broken = failure_phase == "begin"
        handle = store.begin(ExchangeStart("line", "POST", "/v1/messages", "https://synthetic.invalid"))
        assert store.flush()
        broken = True
        store.append(handle, "response", b"pending tail")
        store.finish(handle, status_code=200)
        assert store.flush() and store.health()["pending_recovery"] == 1
        ref = DayRef(store.source_id, handle.day)
        original_retry = store._recovery.retry
        def tracked_retry(*args, **kwargs):
            try:
                return original_retry(*args, **kwargs)
            finally:
                if prepared.is_set():
                    retried.set()
        monkeypatch.setattr(store._recovery, "retry", tracked_retry)
        def maintenance_fault(stage, value):
            nonlocal broken
            if stage == "prepared":
                broken = False
                prepared.set()
                assert retried.wait(3), "Writer must visit retry while deletion owns the day"
        bundles = BundleManager(store, ArtifactStore(tmp_path).start(), fault_hook=maintenance_fault)
        result = Maintenance(bundles).delete([ref], expected_catalog_revision=store.catalog.revision)
        assert result["state"] == "completed"
        assert store.get_days() == []
        assert store.flush()
    finally:
        store.close()
    assert not (tmp_path / "local" / handle.day / "raw.sqlite").exists()
    restarted = CaptureStore(tmp_path).start()
    try:
        assert restarted.get_days() == [] and restarted.list_exchanges() == []
        assert not restarted.health()["degraded"]
    finally:
        restarted.close()


@pytest.mark.parametrize("cause", ["blocked", "busy", "locked"])
def test_recovery_advances_past_one_blocked_batch(cause):
    from types import SimpleNamespace
    from uuid import uuid4
    from ccwa.core.ids import ExchangeKey
    from ccwa.store.types import CaptureHandle
    from ccwa.store.capture_recovery import CaptureRecovery
    source = uuid4()
    pending = CaptureRecovery(64, 1024*1024)
    handles = [CaptureHandle(ExchangeKey(source, uuid4()), "2026-01-01" if i < 32 else "2026-01-02")
               for i in range(33)]
    pending.remember([("finish", h, {}, 0) for h in handles], "database_busy")
    def state(key, day):
        if day == "2026-01-01":
            if cause == "locked":
                raise sqlite3.OperationalError("database is locked")
            return "busy"
        return "writable"
    confirmed = []
    catalog = SimpleNamespace(recovery_state=state, confirm=confirmed.append)
    raw = SimpleNamespace(record=lambda _: {"events": [{"kind": "exchange_end"}]})
    blocked = {(str(source), "2026-01-01")} if cause == "blocked" else set()
    for _ in range(34):
        try:
            pending.retry(catalog, lambda _: raw, lambda *_: None, blocked=blocked)
        except sqlite3.OperationalError:
            assert cause == "locked"
        if confirmed:
            break
    assert confirmed == [handles[-1].key]
    assert len(pending.pending) == 32 and pending.bytes == 32*2048 and not pending.dropped


def test_oldest_failure_is_stable_across_retry_rotation_and_later_messages(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4
    from ccwa.core.ids import ExchangeKey
    from ccwa.store.types import CaptureHandle
    from ccwa.store import capture_recovery
    clock = [0]
    monkeypatch.setattr(capture_recovery, "time", SimpleNamespace(monotonic_ns=lambda: clock[0]))
    tracker = capture_recovery.CaptureRecovery(8, 65536)
    assert tracker.backlog()["oldest_recovery_ms"] is None
    one, two = [CaptureHandle(ExchangeKey(uuid4(), uuid4()), "2026-01-01") for _ in range(2)]
    tracker.remember([("finish", one, {}, 0)], "database_busy")
    clock[0] = 10_000_000
    tracker.remember([("finish", two, {}, 0), ("finish", one, {}, 0)], "database_busy")
    def locked(*_):
        raise sqlite3.OperationalError("database is locked")
    catalog = SimpleNamespace(recovery_state=locked)
    with pytest.raises(sqlite3.OperationalError):
        tracker.retry(catalog, None, None)
    assert tracker.backlog() == {"oldest_recovery_ms": 10, "pending_recovery": 2}
    catalog.recovery_state = lambda key, day: "busy" if key == two.key else "deleted"
    tracker.retry(catalog, None, None)
    clock[0] += 2_000_000
    assert tracker.backlog() == {"oldest_recovery_ms": 2, "pending_recovery": 1}
    catalog.recovery_state = lambda *_: "deleted"
    tracker.retry(catalog, None, None)
    assert tracker.backlog() == {"oldest_recovery_ms": None, "pending_recovery": 0}
