"""Revision-pinned cache, cross-day membership, Unicode sink and annotation histories."""
import hashlib
from uuid import uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.store import CaptureStore, ExchangeStart
from ccwa.store.artifacts import ArtifactStore
from ccwa.store.derived import DerivedStore

VERSIONS = {"schema": 1, "parser": "test1", "dialect": "test1", "known_set": "test1"}


@pytest.fixture
def setup_store(tmp_path):
    recorder = CaptureStore(tmp_path).start()
    handles = []
    for stamp in (1780185599999999, 1780271999999999):
        handle = recorder.begin(ExchangeStart("line", "POST", "/messages", "https://synthetic.invalid", started_utc_us=stamp))
        recorder.offer(handle, "request", b"{}")
        recorder.finish(handle)
        handles.append(handle)
    recorder.flush()
    artifacts = ArtifactStore(tmp_path).start()
    derived = DerivedStore(recorder.catalog, artifacts).start()
    yield recorder, artifacts, derived, handles
    recorder.close()


def test_concurrent_snapshot_creation_waits_for_a_slow_catalog_writer(setup_store, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    import threading
    from ccwa.store import snapshots
    from ccwa.store.db import opened, transaction

    _, _, derived, _ = setup_store
    trying = threading.Event()
    def traced(connection):
        connection.set_trace_callback(lambda sql: trying.set() if sql == "BEGIN IMMEDIATE" else None)
        return transaction(connection)

    monkeypatch.setattr(snapshots, "transaction", traced)
    with ThreadPoolExecutor(1) as pool:
        with opened(derived.catalog.path) as writer, transaction(writer):
            assert writer.execute("PRAGMA busy_timeout").fetchone()[0] == 250
            pending = pool.submit(derived.freeze, {}, "steps.list", "ingest_seq_desc", [])
            assert trying.wait(5)
            # Hold the competing writer beyond the regular recorder timeout.
            with pytest.raises(TimeoutError):
                pending.result(timeout=.4)
        context = pending.result(timeout=5)
    assert derived.get_snapshot(context["snapshot_id"]) == context


def test_snapshot_contention_is_bounded_and_does_not_swallow_other_errors(setup_store, monkeypatch):
    import sqlite3
    from ccwa.store import snapshots
    from ccwa.store.db import opened, transaction

    _, _, derived, _ = setup_store
    context = derived.freeze({}, "sources.list", "discovery_stable", [])
    monkeypatch.setattr(snapshots, "_SNAPSHOT_WAIT_MS", 40)
    with opened(derived.catalog.path) as writer, transaction(writer):
        with pytest.raises(AppError) as busy:
            derived.get_snapshot(context["snapshot_id"])
        assert busy.value.code == "busy"

    def broken(connection):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(snapshots, "transaction", broken)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        derived.get_snapshot(context["snapshot_id"])


def test_protocol_only_ready_without_fake_timeline(setup_store):
    recorder, _, derived, handles = setup_store
    day = DayRef(recorder.source_id, handles[0].day)
    generation = derived.create_generation(day, VERSIONS)
    ref = derived.publish_revision(day, generation, entities=[{"kind": "exchange", "id": handles[0].step_id,
        "data": {"membership": "not_computed", "session_id": None}}], raw_watermarks=recorder.get_watermarks([day]))
    info = derived.generation_info(day, ref)
    assert info["state"] == "ready"
    assert info["capability_states"]["protocol"]["state"] == "ready"
    assert info["capability_states"]["timeline"]["state"] == "not_enabled"
    assert derived.read_entity(day, "exchange", handles[0].step_id, ref)["session_id"] is None
    with pytest.raises(AppError) as error:
        derived.freeze({}, "sessions.list", "ingest_desc", [day], session_id="A")
    assert error.value.code == "capability_unavailable"


def test_capabilities_are_reused_only_for_the_same_validated_revision(setup_store, monkeypatch):
    recorder, _, derived, handles = setup_store
    days = [DayRef(recorder.source_id, handle.day) for handle in handles]
    roots = []
    for day in days:
        generation = derived.create_generation(day, VERSIONS | {"search": "test1"}, ("protocol", "search"))
        roots.append(derived.publish_revision(day, generation, entities=[], raw_watermarks=recorder.get_watermarks([day])))
    calls, original = [], derived.generation_info

    def count(day, root):
        result = original(day, root)
        calls.append(day)
        return result

    monkeypatch.setattr(derived, "generation_info", count)
    first, second = days
    with derived.read_session() as reader:
        reader.maximum = 1
        for _ in range(4):
            derived.require_capability(first, "search", dict(roots[0]))
        with pytest.raises(AppError) as wrong:
            derived.require_capability(first, "timeline", roots[0])
        assert wrong.value.code == "capability_unavailable"
        with pytest.raises(AppError) as stale:
            derived.require_capability(first, "search", roots[0] | {"raw_watermarks": []})
        assert stale.value.code == "source_unavailable"
        derived.require_capability(second, "search", roots[1])
        derived.require_capability(first, "search", roots[0])
    derived.require_capability(first, "search", roots[0])
    assert calls == [first, second, first, first]


def test_snapshot_rechecks_a_changed_revision_inside_a_read_session(setup_store):
    from ccwa.store.db import opened, transaction

    recorder, _, derived, handles = setup_store
    day = DayRef(recorder.source_id, handles[0].day)
    generation = derived.create_generation(day, VERSIONS)
    root = derived.publish_revision(day, generation, entities=[], raw_watermarks=recorder.get_watermarks([day]))
    snapshot = derived.freeze({}, "steps.list", "ingest_desc", [day])
    with derived.read_session():
        derived.require_capability(day, "protocol", root)
        with opened(derived._path(day)) as writer, transaction(writer):
            writer.execute("UPDATE revisions SET raw_watermarks_json='[]' WHERE generation_id=?", (generation,))
        with pytest.raises(AppError) as expired:
            derived.get_snapshot(snapshot["snapshot_id"])
        assert expired.value.code == "cursor_expired" and expired.value.details["reason"] == "generation_removed"
        with pytest.raises(AppError) as stale:
            derived.require_capability(day, "protocol", root)
        assert stale.value.code == "source_unavailable"


def test_same_generation_cross_day_correction_preserves_pages(setup_store):
    recorder, _, derived, handles = setup_store
    days = [DayRef(recorder.source_id, handle.day) for handle in handles]
    vector = recorder.get_watermarks(days)
    generations, refs = [], []
    for day, handle in zip(days, handles):
        generation = derived.create_generation(day, VERSIONS | {"timeline": "test1"}, ("protocol", "timeline"))
        generations.append(generation)
        ref = derived.publish_revision(day, generation, entities=[{"kind": "membership", "id": handle.step_id, "data": {"session": "A"}}], raw_watermarks=vector, activate=False)
        refs.append(day.to_dict() | {"generation_ref": ref})
    members = [{"session_id": "A", "source_id": str(h.key.source_id), "exchange_id": str(h.key.exchange_id),
                "day": h.day, "started_utc_us": index, "membership_state": "computed"} for index, h in enumerate(handles)]
    derived.publish_membership(refs, members)
    frozen = derived.freeze({}, "steps.list", "ingest_desc", days, session_id="A")
    first = derived.list_members("A", frozen["snapshot_id"], limit=1)
    for index, (day, handle, generation) in enumerate(zip(days, handles, generations)):
        new = derived.publish_revision(day, generation, entities=[{"kind": "membership", "id": handle.step_id, "data": {"session": "B"}}],
                                       raw_watermarks=vector, activate=False, expected_revision=1)
        refs[index]["generation_ref"] = new
    derived.publish_membership(refs, [member | {"session_id": "B"} for member in members])
    old = derived.list_members("A", frozen["snapshot_id"])
    assert len(old) == 2 and first[0] == old[0]
    assert {row["cache_revision"] for row in old} == {1}
    next_page = derived.list_members("A", frozen["snapshot_id"], after_exchange=old[0]["source_id"]+":"+old[0]["exchange_id"])
    assert next_page == old[1:]
    assert len(derived.get_snapshot(frozen["snapshot_id"])["resolved_days"]) == 2
    fresh = derived.freeze({}, "steps.list", "ingest_desc", days, session_id="B")
    assert {row["cache_revision"] for row in derived.list_members("B", fresh["snapshot_id"])} == {2}
    old_ref = derived.get_generation(days[0], frozen["snapshot_id"])
    assert derived.read_entity(days[0], "membership", handles[0].step_id, old_ref) == {"session": "A"}


def test_content_stream_unicode_visibility_and_hash(setup_store):
    recorder, _, derived, handles = setup_store
    day = DayRef(recorder.source_id, handles[0].day)
    generation = derived.create_generation(day, VERSIONS)
    text = "甲🙂乙"*20000
    chunks = [text[index:index+4000].encode("utf-8") for index in range(0, len(text), 4000)]
    content = {"part_id": "part", "field": "text", "utf8_bytes": sum(map(len, chunks)), "unicode_chars": len(text),
               "content_hash": hashlib.sha256(text.encode()).hexdigest(), "read_ref": "part/text/hash"}
    derived.put_content(day, generation, content, iter(chunks))
    empty_ref = derived.publish_revision(day, generation, entities=[], raw_watermarks=recorder.get_watermarks([day]))
    with pytest.raises(AppError) as error:
        derived.read_content(day, content["read_ref"], empty_ref)
    assert error.value.code == "not_found"
    ref = derived.publish_revision(day, generation, entities=[{"kind": "part", "id": "part", "data": {"content": content}}], raw_watermarks=recorder.get_watermarks([day]))
    assert derived.read_content(day, content["read_ref"], ref, 3998, 6)["text"] == text[3998:4004]
    with pytest.raises(AppError):
        derived.put_content(day, generation, content | {"read_ref": "bad"}, [b"wrong"])
    with pytest.raises(AppError) as error:
        derived.publish_revision(day, generation, entities=[{"kind": "part", "id": "missing", "data": {"content": content | {"read_ref": "missing"}}}], raw_watermarks=recorder.get_watermarks([day]))
    assert error.value.code == "integrity_failed"


def test_annotation_history_freezes_star_filters(setup_store):
    recorder, artifacts, derived, handles = setup_store
    day = DayRef(recorder.source_id, handles[0].day)
    frozen = derived.freeze({}, "steps.list", "ingest_desc", [day])
    step = handles[0].step_id
    first = artifacts.save_annotation(step, expected_revision=0, star=True, note="first")
    middle = derived.freeze({}, "steps.list", "ingest_desc", [day])
    artifacts.save_annotation(step, expected_revision=1, star=False, note="second")
    assert not artifacts.get_annotation(step, as_of_revision=frozen["annotation_revision"])["star"]
    assert artifacts.get_annotation(step, as_of_revision=middle["annotation_revision"])["note"] == "first"
    assert artifacts.get_annotation(step)["note"] == "second"
    with pytest.raises(AppError) as error:
        artifacts.save_annotation(step, expected_revision=first["revision"], star=True, note="stale")
    assert error.value.code == "revision_conflict"


def test_snapshot_limits_expiry_and_generation_lease(setup_store):
    recorder, artifacts, derived, handles = setup_store
    now = [1_000_000]
    derived.clock_us = lambda: now[0]
    day = DayRef(recorder.source_id, handles[0].day)
    generation = derived.create_generation(day, VERSIONS)
    vector = recorder.get_watermarks([day])
    derived.publish_revision(day, generation, entities=[], raw_watermarks=vector)
    frozen = derived.freeze({}, "steps.list", "ingest_desc", [day], max_snapshots=1)
    next_generation = derived.create_generation(day, VERSIONS | {"parser": "test2"})
    derived.publish_revision(day, next_generation, entities=[], raw_watermarks=vector)
    with pytest.raises(AppError) as error:
        derived.retire_generation(day, generation)
    assert error.value.code == "day_busy"
    derived.retire_generation(day, generation, force=True)
    with pytest.raises(AppError) as error:
        derived.get_snapshot(frozen["snapshot_id"])
    assert error.value.code == "cursor_expired"
    old = derived.freeze({}, "steps.list", "ingest_desc", [day], max_snapshots=1)
    newest = derived.freeze({}, "steps.list", "ingest_desc", [day], max_snapshots=1)
    with pytest.raises(AppError):
        derived.get_snapshot(old["snapshot_id"])
    now[0] += 601*1_000_000
    with pytest.raises(AppError) as error:
        derived.get_snapshot(newest["snapshot_id"])
    assert error.value.code == "cursor_expired"


def test_raw_page_freezes_completion_and_admission(setup_store):
    recorder, _, derived, handles = setup_store
    day = DayRef(recorder.source_id, handles[0].day)
    active = recorder.begin(ExchangeStart("line", "POST", "/", "https://synthetic.invalid", started_utc_us=1780185599000000))
    recorder.append(active, "response", b"prefix")
    recorder.flush()
    context = derived.freeze({}, "steps.list", "ingest_desc", [day])
    first = recorder.list_records_at(context, limit=1)
    assert first[0]["step_id"] == active.step_id and first[0]["capture_state"] == "recording"
    recorder.append(active, "response", b"suffix")
    recorder.finish(active)
    later = recorder.begin(ExchangeStart("line", "GET", "/", "https://synthetic.invalid", started_utc_us=1780185599000000))
    recorder.finish(later)
    recorder.flush()
    assert recorder.list_records_at(context, limit=1) == first
    second = recorder.list_records_at(context, limit=1, before_ingest_seq=first[0]["ingest_seq"])
    assert second[0]["step_id"] == handles[0].step_id
    assert second[0]["day"] == day.day.isoformat()


def test_snapshot_health_distinguishes_expiry_removal_and_unknown_ids(setup_store):
    _, _, store, _ = setup_store
    clock = [1_000_000]
    store.clock_us = lambda: clock[0]
    old = store.freeze({}, "steps.list", "ingest_desc", [], lifetime_seconds=1)
    clock[0] += 1_000_000
    for key in [old["snapshot_id"], "unknown"]:
        with pytest.raises(AppError) as error:
            store.get_snapshot(key)
        assert error.value.code == "cursor_expired"
    assert store.snapshot_health() == {"expired_snapshot_reads": 1, "expired_snapshots_removed": 0}
    current = store.freeze({}, "steps.list", "ingest_desc", [])
    store.release_snapshot(current["snapshot_id"])
    store.freeze({}, "steps.list", "ingest_desc", [])
    assert store.snapshot_health() == {"expired_snapshot_reads": 1, "expired_snapshots_removed": 1}
