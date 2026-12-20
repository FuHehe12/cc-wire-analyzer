"""REC-06: real disposable SQLite files, persisted cold intent and query leases."""
import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.workers import ReplayWorkers
from ccwa.store.derived import DerivedStore
from ccwa.store.read_session import FactReadSession
from test_timeline_store import system, record, publish

DAY_US = 86_400_000_000


def prepared(system):
    handle = record(system)
    publish(system)
    day = DayRef(system[0].source_id, handle.day)
    return handle, day


def test_zero_disables_cleanup_and_read_access_postpones_it(system):
    _, day = prepared(system)
    store = system[2]
    clock = [store.clock_us()+8*DAY_US]
    store.clock_us = lambda: clock[0]
    assert store.cache.candidates(7) == [day]
    worker = ReplayWorkers(system[0], store, lambda: None, cache_days=lambda: 0)
    worker.cache_jobs.tick()
    assert store.get_generation(day) is not None and not store.cache.candidates(0)
    context = store.freeze({}, "steps.list", "ingest_seq_desc", [day])
    assert not store.cache.candidates(7)
    stamp = store.cache.states()[(str(day.source_id), day.day.isoformat())]["last_accessed_at"]
    clock[0] += 100
    store.get_snapshot(context["snapshot_id"])
    assert store.cache.states()[(str(day.source_id), day.day.isoformat())]["last_accessed_at"] == stamp+100
    store.release_snapshot(context["snapshot_id"])


def test_live_snapshot_blocks_eviction_and_expiry_is_explicit(system):
    _, day = prepared(system)
    store = system[2]
    context = store.freeze({}, "steps.list", "ingest_seq_desc", [day])
    old = store.get_generation(day)
    with pytest.raises(AppError) as exc:
        store.cache.evict(system[0], day)
    assert exc.value.code == "day_busy" and store.get_generation(day) == old
    store.clock_us = lambda: context["expires_at"]+1
    assert store.cache.evict(system[0], day)
    with pytest.raises(AppError) as exc:
        store.get_snapshot(context["snapshot_id"])
    assert exc.value.code == "cursor_expired"


def test_eviction_keeps_facts_annotations_and_membership_but_removes_derived(system):
    handle, day = prepared(system)
    raw, artifacts, store = system[:3]
    artifacts.save_annotation(handle.step_id, expected_revision=0, star=True, note="synthetic note")
    wire = raw.read_raw(handle.step_id, "request").bytes
    assert store._path(day).exists()
    assert store.cache.evict(raw, day)
    assert not store._path(day).exists() and raw.catalog.path_for(day).exists()
    assert raw.read_raw(handle.step_id, "request").bytes == wire
    assert artifacts.get_annotation(handle.step_id)["note"] == "synthetic note"
    assert store.get_generation(day) is None
    assert not store.cache.timeline_ready({str(day.source_id)})
    # A new store/worker process must retain this decision.
    restarted = DerivedStore(raw.catalog, artifacts).start()
    assert restarted.cache.states()[(str(day.source_id), day.day.isoformat())]["state"] == "cold"
    assert day not in restarted.cache.poll_days()


def test_active_recording_and_open_fact_reader_protect_the_day(system):
    handle, day = prepared(system)
    raw, _, store = system[:3]
    with FactReadSession(raw) as reader:
        reader.get_exchange(handle.step_id)
        with pytest.raises(AppError) as exc:
            store.cache.evict(raw, day)
        assert exc.value.code == "day_busy"
    active = raw.begin({"line_id": "synthetic", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "started_utc_us": 1780185599999999})
    assert active is not None
    try:
        with pytest.raises(AppError) as exc:
            store.cache.evict(raw, day)
        assert exc.value.code == "recording_active"
    finally:
        raw.finish(active, status_code=200)
        assert raw.flush()


def test_prepared_eviction_recovers_and_never_offers_dangling_root(system):
    _, day = prepared(system)
    raw, artifacts, store = system[:3]
    def interrupt(point):
        assert point == "prepared"
        raise RuntimeError("simulated interruption")
    with pytest.raises(RuntimeError):
        store.cache.evict(raw, day, fault=interrupt)
    assert store._path(day).exists() and store.get_generation(day) is None
    with pytest.raises(AppError) as exc:
        store.freeze({}, "steps.list", "ingest_seq_desc", [day])
    assert exc.value.code == "day_busy"
    restarted = DerivedStore(raw.catalog, artifacts).start()
    restarted.cache.recover(raw)
    assert not restarted._path(day).exists() and not restarted.cache.poll_days()


def test_new_raw_receipt_wakes_only_that_cold_day(system):
    _, day = prepared(system)
    store = system[2]
    store.cache.evict(system[0], day)
    assert not store.cache.poll_days()
    record(system, session="new synthetic input")
    assert store.cache.poll_days() == [day]


def test_directory_does_not_reset_cache_access_time(system):
    _, day = prepared(system)
    store = system[2]
    prior = store.cache.states()[(str(day.source_id), day.day.isoformat())]["last_accessed_at"]
    store.clock_us = lambda: prior+8*DAY_US
    context = store.freeze({}, "sources.dates", "discovery_stable", [day])
    store.get_snapshot(context["snapshot_id"])
    assert store.cache.candidates(7) == [day]
    store.release_snapshot(context["snapshot_id"])


def test_retiring_private_generation_also_removes_fts_occurrences(system):
    _, day = prepared(system)
    raw, _, store = system[:3]
    from ccwa.store.db import opened
    private = ReplayWorkers(raw, store, lambda: None).replay_day(raw.get_watermarks([day])[0], force=True)
    generation = private["generation_ref"]["generation_id"]
    live = store.get_generation(day)
    with opened(store._path(day), readonly=True) as connection:
        assert connection.execute("SELECT COUNT(*) FROM search_documents WHERE generation_id=?", (generation,)).fetchone()[0] > 0
    store.retire_generation(day, generation)
    with opened(store._path(day), readonly=True) as connection:
        for table in ("search_documents", "search_occurrences", "search_steps"):
            assert connection.execute(f"SELECT COUNT(*) FROM {table} WHERE generation_id=?", (generation,)).fetchone()[0] == 0
    assert store.get_generation(day) == live
