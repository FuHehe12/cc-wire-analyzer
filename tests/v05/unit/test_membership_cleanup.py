"""Replaced membership rows can outlive publication only while leased."""
import sqlite3

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.workers import ReplayWorkers
from ccwa.store.db import opened, transaction
from ccwa.store.derived import DerivedStore
from test_timeline_store import system, record, read


def publish(system):
    # Exercise full replacement on every pass, so pruning still has to deal
    # with all historical intervals even when ordinary appends reuse them.
    raw, _, store, _, publisher = system
    worker = ReplayWorkers(raw, store, lambda: None)
    staged = [worker.replay_day(mark, force=True) for mark in raw.get_watermarks()]
    return publisher.refresh(staged)


def counts(store):
    with opened(store.catalog.path, readonly=True) as db:
        return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("session_members", "client_session_members", "thread_members"))


def tick(system):
    ReplayWorkers(system[0], system[2], lambda: None).cache_jobs.tick()


def test_replaced_members_held_by_two_snapshots_expire_separately(system):
    raw, artifacts, store = system[:3]
    clock = [store.clock_us()]
    store.clock_us = lambda: clock[0]
    handle = record(system)
    publish(system)
    old = read(system)
    session = old["data"]["items"][0]["session_id"]
    original = store.list_members(session, old["snapshot_id"])
    assert len(original) == 1
    clock[0] += 1_000_000
    record(system)
    publish(system)
    middle = read(system)
    rows = store.list_members(session, middle["snapshot_id"])
    assert len(rows) == 2
    record(system)
    publish(system)
    tick(system)
    assert counts(store) == (6, 6, 6)
    assert store.list_members(session, old["snapshot_id"]) == original
    assert read(system, params={"snapshot_id": old["snapshot_id"]})["data"] == old["data"]
    clock[0] = store.get_snapshot(old["snapshot_id"])["expires_at"]
    tick(system)
    assert counts(store) == (5, 5, 5)
    assert store.list_members(session, middle["snapshot_id"]) == rows
    assert read(system, params={"snapshot_id": middle["snapshot_id"]})["data"] == middle["data"]
    with pytest.raises(AppError) as expired:
        store.get_snapshot(old["snapshot_id"])
    assert expired.value.code == "cursor_expired"
    store.release_snapshot(middle["snapshot_id"])
    restarted = DerivedStore(raw.catalog, artifacts, clock_us=store.clock_us).start()
    tick((raw, artifacts, restarted))
    assert counts(store) == (3, 3, 3)
    assert read(system)["data"]["items"][0]["step_count"] == 3
    assert raw.read_raw(handle.step_id, "request").capture_state == "complete"


def test_reclaim_rolls_back_session_rows_with_client_lookup_and_keeps_current_members(system):
    raw, _, store = system[:3]
    handle = record(system)
    publish(system)
    record(system)
    publish(system)
    day = DayRef(raw.source_id, handle.day)
    live = store.get_generation(day)
    assert counts(store) == (3, 3, 3)
    with opened(store.catalog.path) as db:
        db.execute("""CREATE TRIGGER stop_cleanup BEFORE DELETE ON client_session_members
            BEGIN SELECT RAISE(ABORT, 'synthetic interruption'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="synthetic interruption"):
            tick(system)
        db.execute("DROP TRIGGER stop_cleanup")
    assert counts(store) == (3, 3, 3)
    tick(system)
    assert counts(store) == (2, 2, 2)
    assert store.get_generation(day) == live
    assert read(system)["data"]["items"][0]["step_count"] == 2


def test_expired_thread_only_and_session_only_members_are_pruned_independently(system):
    store = system[2]
    handle = record(system)
    publish(system)
    with opened(store.catalog.path) as db, transaction(db):
        db.execute("DELETE FROM session_members")
        db.execute("DELETE FROM client_session_members")
    publish(system)
    assert counts(store) == (1, 1, 2)
    tick(system)
    assert counts(store) == (1, 1, 1)
    with opened(store.catalog.path) as db, transaction(db):
        db.execute("DELETE FROM thread_members")
    publish(system)
    assert counts(store) == (2, 2, 1)
    tick(system)
    assert counts(store) == (1, 1, 1)
    assert system[0].read_raw(handle.step_id, "response").capture_state == "complete"


def test_bounded_cleanup_preserves_earlier_thread_ids_including_missing_steps(system):
    raw, _, store = system[:3]
    handle = record(system)
    record(system)
    publish(system)
    publish(system)
    former = "thread_" + "c" * 32
    with opened(store.catalog.path) as db, transaction(db):
        db.execute("UPDATE thread_members SET thread_id=? WHERE valid_to_catalog_revision IS NOT NULL", (former,))
    publish(system)
    day = DayRef(raw.source_id, handle.day)
    view = store.freeze({}, "threads.list", "timeline_stable", [day])
    corrected = store.thread_history(former, view)
    assert corrected["status"] == "superseded" and corrected["examined_steps"] == 2
    assert counts(store) == (6, 6, 6)
    store.cache.prune_members(batch_size=1, max_batches=1)
    assert counts(store) == (5, 5, 5)
    with opened(store.catalog.path) as db, transaction(db):
        db.execute("UPDATE thread_members SET valid_to_catalog_revision=? WHERE exchange_id=? AND valid_to_catalog_revision IS NULL",
                   (view["membership_catalog_revision"] + 1, str(handle.key.exchange_id)))
    tick(system)
    assert counts(store) == (2, 2, 4)
    assert store.thread_history(former, view) == corrected
    later = view | {"membership_catalog_revision": view["membership_catalog_revision"] + 1}
    partial = store.thread_history(former, later)
    assert partial["status"] == "partial" and partial["missing_steps"] == 1


def test_history_without_successors_never_needs_the_catalog_writer(system):
    raw, _, store = system[:3]
    record(system)
    publish(system)
    with opened(raw.catalog.path) as db, transaction(db):
        db.execute("UPDATE thread_members SET valid_to_catalog_revision=valid_from_catalog_revision+1")
    record(system)
    publish(system)
    with opened(raw.catalog.path) as db, transaction(db):
        db.execute("UPDATE thread_members SET thread_id=? WHERE valid_to_catalog_revision IS NOT NULL",
                   ("thread_" + "a" * 32,))
    store.cache.prune_members()
    assert counts(store) == (2, 2, 3)
    with opened(raw.catalog.path) as writer, transaction(writer):
        store.cache.prune_members()
    assert counts(store) == (2, 2, 3)
