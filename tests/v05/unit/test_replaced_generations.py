"""Only formerly public, unleased generations are disposable on hot days."""
import sqlite3

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.workers import ReplayWorkers
from ccwa.store.db import opened
from ccwa.store.derived import DerivedStore
from ccwa.store.search import SearchIndex
from test_timeline_store import system, record, publish


def replace(system, day):
    raw, _, store = system[:3]
    w = ReplayWorkers(raw, store, lambda: None)
    private = w.replay_day(raw.get_watermarks([day])[0], force=True)
    result = w.timeline.refresh([private])
    w.discard([private])
    assert result["steps"] >= 1
    return store.get_generation(day)


def tick(raw, store):
    worker = ReplayWorkers(raw, store, lambda: None, cache_days=lambda: 0)
    with worker.publication_lock:
        worker.cache_jobs.tick()


def ids(store, day):
    with opened(store._path(day), readonly=True) as db:
        return {row[0] for row in db.execute("SELECT generation_id FROM generations")}


def test_retained_snapshot_does_not_block_unrelated_old_generation_and_private_resume(system):
    raw, artifacts, store = system[:3]
    h = record(system)
    day = DayRef(raw.source_id, h.day)
    publish(system)
    old = store.get_generation(day)
    view = store.freeze({}, "steps.list", "ingest_seq_desc", [day])
    body = raw.read_raw(h.step_id, "request").bytes
    artifacts.save_annotation(h.step_id, expected_revision=0, star=True, note="kept")
    w = ReplayWorkers(raw, store, lambda: None)
    private = w.replay_day(raw.get_watermarks([day])[0], force=True)
    spare = private["generation_ref"]
    middle = replace(system, day)
    newest = replace(system, day)
    store = DerivedStore(raw.catalog, artifacts).start()
    tick(raw, store)
    assert ids(store, day) == {x["generation_id"] for x in (old, spare, newest)}
    assert store.get_generation(day, view["snapshot_id"]) == old
    assert store.validate_ref(day, spare) == spare
    assert list(SearchIndex(store).candidates(day, old, ["hello"], step_id=h.step_id))
    store.clock_us = lambda: view["expires_at"]
    tick(raw, store)
    assert ids(store, day) == {spare["generation_id"], newest["generation_id"]}
    with opened(store._path(day), readonly=True) as db:
        for table in ("search_documents", "search_occurrences", "search_steps", "entities", "contents", "content_chunks", "revisions"):
            assert not db.execute(f"SELECT 1 FROM {table} WHERE generation_id IN (?,?)",
                                  (old["generation_id"], middle["generation_id"])).fetchone()
        assert db.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchone()
    assert store.get_generation(day) == newest
    assert list(SearchIndex(store).candidates(day, newest, ["hello"], step_id=h.step_id))
    assert raw.read_raw(h.step_id, "request").bytes == body
    assert artifacts.get_annotation(h.step_id)["note"] == "kept"


def test_reclaim_rolls_back_partial_fts_purge_and_restarts(system):
    raw, artifacts, store = system[:3]
    h = record(system)
    day = DayRef(raw.source_id, h.day)
    publish(system)
    old = store.get_generation(day)
    new = replace(system, day)
    with opened(store._path(day)) as db:
        db.execute("""CREATE TRIGGER interrupt BEFORE DELETE ON revisions
            BEGIN SELECT RAISE(ABORT, 'synthetic interruption'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="synthetic interruption"):
            tick(raw, store)
        db.execute("DROP TRIGGER interrupt")
    assert list(SearchIndex(store).candidates(day, old, ["hello"], step_id=h.step_id))
    assert store.get_generation(day) == new
    store = DerivedStore(raw.catalog, artifacts).start()
    tick(raw, store)
    assert ids(store, day) == {new["generation_id"]}
    assert list(SearchIndex(store).candidates(day, new, ["hello"], step_id=h.step_id))


def test_republished_generation_survives_and_one_tick_reclaims_at_most_one(system):
    raw, _, store = system[:3]
    h = record(system)
    day = DayRef(raw.source_id, h.day)
    publish(system)
    old = store.get_generation(day)
    replace(system, day)
    replace(system, day)
    store.publish_roots([day.to_dict() | {"generation_ref": old}])
    tick(raw, store)
    assert len(ids(store, day)) == 2
    tick(raw, store)
    assert ids(store, day) == {old["generation_id"]}
    assert store.get_generation(day) == old


def test_evicted_day_with_queued_replacement_remains_cold(system, monkeypatch):
    from ccwa.store.read_session import FactReadSession
    raw, _, store = system[:3]
    h = record(system)
    day = DayRef(raw.source_id, h.day)
    publish(system)
    replace(system, day)
    assert store.cache.evict(raw, day)
    monkeypatch.setattr(FactReadSession, "_day", lambda *args: pytest.fail("cold file was opened"))
    tick(raw, store)
    assert store.get_generation(day) is None
    assert not store._path(day).exists()
    assert raw.read_raw(h.step_id, "request").capture_state == "complete"


def test_interrupted_after_commit_keeps_recording_and_finishes_on_restart(system, monkeypatch):
    from ccwa.store import snapshots
    raw, artifacts, store = system[:3]
    h = record(system)
    day = DayRef(raw.source_id, h.day)
    publish(system)
    current = replace(system, day)
    added = []
    erase = snapshots.erase_generation
    def interrupt(*args):
        with pytest.raises(AppError) as guarded:
            with raw.maintenance_guard([day]):
                pytest.fail("raw date must remain readable")
        assert guarded.value.code == "day_busy"
        added.append(record(system, session="during-delete"))
        assert raw.health()["failed_count"] == 0
        erase(*args)
        raise RuntimeError("after derived commit")
    with monkeypatch.context() as patch:
        patch.setattr(snapshots, "erase_generation", interrupt)
        with pytest.raises(RuntimeError, match="after derived commit"):
            tick(raw, store)
    assert ids(store, day) == {current["generation_id"]}
    store = DerivedStore(raw.catalog, artifacts).start()
    tick(raw, store)
    assert store.get_generation(day) == current
    with opened(store.catalog.path, readonly=True) as db:
        assert not db.execute("SELECT 1 FROM replaced_generations").fetchone()
    assert raw.read_raw(added[0].step_id, "request").capture_state == "complete"


def test_discarding_private_candidate_does_not_occupy_catalog_writer(system, monkeypatch):
    from ccwa.store import snapshots
    raw, _, store = system[:3]
    h = record(system)
    day = DayRef(raw.source_id, h.day)
    publish(system)
    current = store.get_generation(day)
    worker = ReplayWorkers(raw, store, lambda: None)
    spare = worker.replay_day(raw.get_watermarks([day])[0], force=True)
    erase = snapshots.erase_generation
    extra = []
    def concurrent(*args):
        extra.append(record(system, session="private-delete"))
        assert not raw.health()["failed_count"]
        with pytest.raises(AppError) as conflict:
            with raw.maintenance_guard([day]):
                pytest.fail("day deletion during cleanup")
        assert conflict.value.code == "day_busy"
        erase(*args)
    monkeypatch.setattr(snapshots, "erase_generation", concurrent)
    worker.discard([spare])
    assert store.get_generation(day) == current
    assert ids(store, day) == {current["generation_id"]}
    assert raw.read_raw(extra[0].step_id, "request").capture_state == "complete"


def test_stale_reader_cannot_publish_erased_revision(system):
    raw, _, store = system[:3]
    h = record(system)
    day = DayRef(raw.source_id, h.day)
    publish(system)
    current = store.get_generation(day)
    worker = ReplayWorkers(raw, store, lambda: None)
    spare = worker.replay_day(raw.get_watermarks([day])[0], force=True)
    with store.read_session():
        store.validate_ref(day, spare["generation_ref"])
        worker.discard([spare])
        with pytest.raises(AppError) as missing:
            store.publish_roots([spare])
        assert missing.value.code == "source_unavailable"
    assert store.get_generation(day) == current
