"""Deletion includes failed captures that never obtained an ingestion receipt."""
import sqlite3
import threading
import time

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.store import CaptureStore, ExchangeStart
from ccwa.store.bundle import BundleManager
from ccwa.store.maintenance import Maintenance


STAMP = 1780185599999999
DAY_US = 86_400_000_000


def record(store, stamp=STAMP, body=b"synthetic recording"):
    handle = store.begin(ExchangeStart("line", "POST", "/messages",
        "https://synthetic.invalid", started_utc_us=stamp))
    assert handle is not None
    store.append(handle, "request", body)
    store.finish(handle)
    assert store.flush()
    return handle


def fail_reservation(*args):
    raise sqlite3.OperationalError("database is locked")


def await_recovery(store):
    deadline = time.monotonic() + 3
    while store.health()["pending_recovery"] and time.monotonic() < deadline:
        time.sleep(.01)
    assert store.health()["pending_recovery"] == 0
    assert store.flush()


def delete(store, handle, **kwargs):
    return Maintenance(BundleManager(store, **kwargs)).delete(
        [DayRef(store.source_id, handle.day)], expected_catalog_revision=store.catalog.revision)


def test_delete_cancels_unreserved_capture_but_accepts_new_capture(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path).start()
    try:
        first = record(store)
        reserve = store.catalog.reserve
        monkeypatch.setattr(store.catalog, "reserve", fail_reservation)
        failed = record(store)
        assert store.health()["pending_recovery"] == 1
        assert delete(store, first)["state"] == "completed"
        monkeypatch.setattr(store.catalog, "reserve", reserve)
        await_recovery(store)
        assert store.get_days() == []
        assert store.list_exchanges() == []
        assert not (tmp_path / "local" / first.day / "raw.sqlite").exists()
        fresh = record(store, body=b"new after deletion")
        assert store.read_raw(fresh.step_id, "request").bytes == b"new after deletion"
        assert [row["step_id"] for row in store.list_exchanges()] == [fresh.step_id]
        with pytest.raises(AppError) as error:
            store.get_exchange(failed.step_id)
        assert error.value.code == "not_found"
    finally:
        store.close()
    restarted = CaptureStore(tmp_path).start()
    try:
        assert [row["step_id"] for row in restarted.list_exchanges()] == [fresh.step_id]
        assert restarted.read_raw(fresh.step_id, "request").bytes == b"new after deletion"
    finally:
        restarted.close()


def test_failed_delete_preserves_pending_and_existing_facts(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path).start()
    try:
        first = record(store)
        reserve = store.catalog.reserve
        monkeypatch.setattr(store.catalog, "reserve", fail_reservation)
        failed = record(store)
        with pytest.raises(AppError) as error:
            Maintenance(BundleManager(store)).delete([DayRef(store.source_id, first.day)],
                expected_catalog_revision=store.catalog.revision + 1)
        assert error.value.code == "revision_conflict"
        assert store.health()["pending_recovery"] == 1
        assert store.read_raw(first.step_id, "request").bytes == b"synthetic recording"
        monkeypatch.setattr(store.catalog, "reserve", reserve)
        await_recovery(store)
        assert store.get_exchange(failed.step_id)["capture_state"] == "partial"
        assert len(store.list_exchanges()) == 2
    finally:
        store.close()


def test_delete_only_cancels_selected_day_while_writer_retries(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path).start()
    try:
        first = record(store)
        other = record(store, STAMP + DAY_US, body=b"other day")
        reserve = store.catalog.reserve
        monkeypatch.setattr(store.catalog, "reserve", fail_reservation)
        failed = record(store)
        other_failed = record(store, STAMP + DAY_US)
        prepared, retried = threading.Event(), threading.Event()
        original_retry = store._recovery.retry

        def tracked_retry(*args, **kwargs):
            try:
                return original_retry(*args, **kwargs)
            finally:
                if prepared.is_set():
                    retried.set()

        monkeypatch.setattr(store._recovery, "retry", tracked_retry)

        def during_delete(stage, value):
            if stage == "prepared":
                monkeypatch.setattr(store.catalog, "reserve", reserve)
                prepared.set()
                assert retried.wait(3)

        assert delete(store, first, fault_hook=during_delete)["state"] == "completed"
        await_recovery(store)
        assert {row["step_id"] for row in store.list_exchanges()} == {other.step_id, other_failed.step_id}
        assert store.read_raw(other.step_id, "request").bytes == b"other day"
        assert store.get_exchange(other_failed.step_id)["capture_state"] == "partial"
        assert store.catalog.recovery_state(failed.key, failed.day) == "deleted"
    finally:
        store.close()


def test_new_same_day_capture_precedes_deleted_pending_retry(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path).start()
    try:
        first = record(store)
        reserve = store.catalog.reserve
        monkeypatch.setattr(store.catalog, "reserve", fail_reservation)
        failed = record(store)
        retry = store._recovery.retry
        monkeypatch.setattr(store._recovery, "retry", lambda *args, **kwargs: 0)
        assert delete(store, first)["state"] == "completed"
        monkeypatch.setattr(store.catalog, "reserve", reserve)
        fresh = record(store, body=b"new day already exists")
        assert store.health()["pending_recovery"] == 1
        monkeypatch.setattr(store._recovery, "retry", retry)
        await_recovery(store)
        assert [row["step_id"] for row in store.list_exchanges()] == [fresh.step_id]
        assert store.catalog.recovery_state(failed.key, failed.day) == "deleted"
        assert store.read_raw(fresh.step_id, "request").bytes == b"new day already exists"
    finally:
        store.close()


def test_delete_other_source_keeps_local_pending(tmp_path, monkeypatch):
    foreign = CaptureStore(tmp_path / "foreign").start()
    try:
        imported = record(foreign)
        package = tmp_path / "foreign.ccwa"
        BundleManager(foreign).export([DayRef(foreign.source_id, imported.day)], package)
    finally:
        foreign.close()
    store = CaptureStore(tmp_path / "local").start()
    try:
        first = record(store)
        manager = BundleManager(store)
        preview = manager.preview(package)
        manager.confirm(preview["preview_token"])
        reserve = store.catalog.reserve
        monkeypatch.setattr(store.catalog, "reserve", fail_reservation)
        failed = record(store)
        result = Maintenance(manager).delete([DayRef(imported.key.source_id, imported.day)],
            expected_catalog_revision=store.catalog.revision)
        assert result["state"] == "completed"
        assert store.health()["pending_recovery"] == 1
        monkeypatch.setattr(store.catalog, "reserve", reserve)
        await_recovery(store)
        assert {row["step_id"] for row in store.list_exchanges()} == {first.step_id, failed.step_id}
        assert store.read_raw(first.step_id, "request").bytes == b"synthetic recording"
        assert store.get_exchange(failed.step_id)["capture_state"] == "partial"
    finally:
        store.close()


@pytest.mark.parametrize("point", ["prepared", "after_move", "catalog_committed", "after_cleanup"])
def test_interrupted_delete_recovers_without_reviving_unreserved_capture(tmp_path, monkeypatch, point):
    store = CaptureStore(tmp_path).start()
    try:
        first = record(store)
        reserve = store.catalog.reserve
        monkeypatch.setattr(store.catalog, "reserve", fail_reservation)
        failed = record(store)

        def interrupt(stage, value):
            if stage == point:
                raise RuntimeError("synthetic deletion interruption")

        with pytest.raises(RuntimeError, match="synthetic deletion interruption"):
            delete(store, first, fault_hook=interrupt)
        monkeypatch.setattr(store.catalog, "reserve", reserve)
        if point in {"catalog_committed", "after_cleanup"}:
            await_recovery(store)
            assert store.get_days() == []
        else:
            # No successful deletion yet: retain the pending summary and block it.
            assert store.health()["pending_recovery"] == 1
            assert store.catalog.recovery_state(failed.key, failed.day) == "busy"
    finally:
        store.close()
    restarted = CaptureStore(tmp_path).start()
    try:
        assert restarted.get_days() == []
        assert restarted.list_exchanges() == []
        assert restarted.catalog.recovery_state(failed.key, failed.day) == "deleted"
        fresh = record(restarted, body=b"after restart")
        assert restarted.read_raw(fresh.step_id, "request").bytes == b"after restart"
    finally:
        restarted.close()
