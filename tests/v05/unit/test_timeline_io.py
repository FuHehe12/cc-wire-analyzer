"""Cache batching, rollback and bounded connection reuse on synthetic history."""
import cProfile
import hashlib
import io
import pstats
import sqlite3
import time
from uuid import uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.workers import ReplayWorkers
from ccwa.query.reads import ReadService
from ccwa.store.read_session import FactReadSession
from ccwa.query.cursors import canonical
from ccwa.query.read_contracts import descriptor_schema
from ccwa.core.schema import validate_json
from urllib.parse import parse_qs, urlsplit
from test_timeline_store import system, record


def content(value, name):
    return {"part_id": name, "field": "text", "utf8_bytes": len(value.encode()), "unicode_chars": len(value),
            "content_hash": hashlib.sha256(value.encode()).hexdigest(), "read_ref": name}


def test_timeline_value_cache_is_bounded_local_and_still_checks_for_cancellation():
    from types import SimpleNamespace
    from ccwa.protocol.types import ContentRef
    from ccwa.query.timeline_workers import TimelinePublisher

    day = DayRef(uuid4(), "2026-05-30")
    reads, active = [], True
    def fetch(day, key, root, offset, length):
        reads.append((key, root))
        return {"text": key[0]*length, "total_chars": length}
    def item(name, size=1):
        return ContentRef("part", "content", size, size, "same-digest", name)
    publisher = TimelinePublisher(None, SimpleNamespace(read_content=fetch), checkpoint=lambda: active)
    work = SimpleNamespace(get=lambda bucket, key: (str(day.source_id), day.day.isoformat()))
    read = publisher._reader(work, {day: "first"})
    assert read(item("a")) == read(item("a")) == b"a"
    assert read(item("b")) == b"b" and len(reads) == 2
    for _ in range(2):
        assert len(read(item("medium", 1536))) == 1536
    assert reads.count(("medium", "first")) == 1
    for i in range(1024):
        read(item(f"x{i}"))
    read(item("a"))
    assert reads.count(("a", "first")) == 2
    for _ in range(2):
        assert len(read(item("large", 4096))) == 4096
    assert reads.count(("large", "first")) == 2
    publisher._reader(work, {day: "next"})(item("a"))
    assert reads[-1] == ("a", "next")
    active = False
    with pytest.raises(AppError) as stopped:
        read(item("a"))
    assert stopped.value.code == "busy"
    assert stopped.value.details["reason"] == "timeline_cancelled"


@pytest.mark.parametrize("operation", ["sessions.list", "threads.list", "search.list", "sources.dates"])
def test_query_checkpoints_reuse_writers_but_commit_each_change(system, monkeypatch, operation):
    from threading import get_ident
    from ccwa.query.analysis_service import AnalysisService
    from ccwa.query.discovery_service import DiscoveryService
    from ccwa.query.jobs import JobManager
    from ccwa.query.timeline_jobs import TimelineQueries
    from ccwa.store import db, derived_io
    from test_timeline_store import publish

    record(system)
    publish(system)
    raw, artifacts, derived, *_ = system
    writers = {raw.catalog.path: [], artifacts.path: []}
    service = {"search.list": AnalysisService, "sources.dates": DiscoveryService}.get(operation, TimelineQueries)
    original, connect = service.run, db.connect
    readers, open_reader = [], derived_io.open_reader

    def measured(self, job, args):
        worker = get_ident()
        def track_reader(store, day):
            reader = open_reader(store, day)
            if store is derived and get_ident() == worker:
                readers.append(reader)
            return reader

        def count(path, *, readonly=False):
            connection = connect(path, readonly=readonly)
            if get_ident() == worker and not readonly and path in writers:
                commits = []
                connection.set_trace_callback(lambda sql: commits.append(sql) if sql == "COMMIT" else None)
                writers[path].append((connection, commits))
            return connection
        with monkeypatch.context() as scope:
            if service is TimelineQueries:
                save = job.save_part
                def checked_save(*args):
                    assert getattr(derived._io, "reader", None) is None
                    return save(*args)
                scope.setattr(job, "save_part", checked_save)
            scope.setattr(db, "connect", count)
            scope.setattr(derived_io, "open_reader", track_reader)
            value = original(self, job, args)
        for connection in readers:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                connection.execute("SELECT 1")
        for entries in writers.values():
            for connection, _ in entries:
                with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                    connection.execute("SELECT 1")
        return value

    monkeypatch.setattr(service, "run", measured)
    monkeypatch.setattr(service, "should_defer", lambda *args: True)
    jobs = JobManager(artifacts)
    reads = ReadService(raw, derived, artifacts, jobs=jobs)
    analysis = reads if service is TimelineQueries else service(reads, jobs).start()
    jobs.start()
    try:
        args = {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"}
        if operation == "search.list":
            args["q"] = "hello"
        elif operation == "sources.dates":
            args["_context"] = {"path": {"id": str(raw.source_id)}}
        page = analysis.read(operation, args)
        assert jobs.wait_idle(20)
        assert jobs.get(page["data"]["job"]["job_id"])["state"] == "succeeded"
        assert [len(entries) for entries in writers.values()] == [1, 1]
        assert all(len(entries[0][1]) >= 2 for entries in writers.values())
        # Timeline checks at admission, the data batch and the final empty batch.
        assert len(readers) == (3 if service is TimelineQueries else 1)
    finally:
        jobs.close()


def test_query_readers_reuse_catalog_and_annotation_handles_but_not_day_leases(system, monkeypatch):
    from ccwa.store.query_io import query_checkpoints

    handle = record(system)
    raw, artifacts = system[:2]
    day = DayRef(raw.source_id, handle.day)
    revision = artifacts.annotation_revision
    opened, connect = [], sqlite3.connect

    def track(path, *args, **kwargs):
        connection = connect(path, *args, **kwargs)
        if "mode=ro" in str(path) and any(item.name in str(path) for item in (raw.catalog.path, artifacts.path)):
            opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", track)
    with query_checkpoints():
        for _ in range(2):
            assert raw.catalog.path_for(day).is_file()
            with FactReadSession(raw) as facts:
                assert facts.get_exchange(handle.step_id)["step_id"] == handle.step_id
            assert not any(raw._read_leases.values())
            assert not artifacts.annotations_at([handle.step_id], revision)[handle.step_id]["star"]
        artifacts.save_annotation(handle.step_id, expected_revision=0, star=True)
        assert artifacts.get_annotation(handle.step_id)["star"]
        assert not artifacts.get_annotation(handle.step_id, as_of_revision=revision)["star"]
    assert len(opened) == 2
    for connection in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")


def test_checkpoint_rollback_is_private_and_closes_handles_on_failure(tmp_path):
    from ccwa.store.db import transaction
    from ccwa.store.query_io import checkpoint_connection, query_checkpoints

    path = tmp_path / "progress.sqlite"
    with pytest.raises(RuntimeError, match="interrupt"), query_checkpoints():
        with checkpoint_connection(path) as writer, transaction(writer):
            writer.execute("CREATE TABLE progress(step INTEGER)")
        with checkpoint_connection(path) as same, transaction(same):
            assert same is writer
            same.execute("INSERT INTO progress VALUES(1)")
            with checkpoint_connection(path) as nested:
                assert nested.execute("SELECT * FROM progress").fetchall() == []
            raise RuntimeError("interrupt")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        writer.execute("SELECT 1")
    with checkpoint_connection(path, readonly=True) as fresh:
        assert fresh.execute("SELECT * FROM progress").fetchall() == []


def test_batched_annotations_share_connection_and_keep_frozen_revision(system, monkeypatch):
    handles = [record(system) for _ in range(3)]
    artifacts = system[1]
    artifacts.save_annotation(handles[0].step_id, expected_revision=0, star=True, note="before")
    revision = artifacts.annotation_revision
    artifacts.save_annotation(handles[0].step_id, expected_revision=1, star=False, note="after")
    connections, original = [], sqlite3.connect
    def opened(*args, **kwargs):
        connections.append(args[0])
        return original(*args, **kwargs)
    monkeypatch.setattr(sqlite3, "connect", opened)
    values = artifacts.annotations_at([h.step_id for h in handles], revision)
    assert len(connections) == 1
    assert values[handles[0].step_id]["note"] == "before"
    assert values[handles[0].step_id]["star"]
    assert not values[handles[1].step_id]["star"]


def test_batch_rollback_and_scoped_visibility(system, monkeypatch):
    handle = record(system)
    raw, _, derived, _, _ = system
    day = DayRef(raw.source_id, handle.day)
    generation = derived.create_generation(day, {"schema": 1, "parser": "test", "dialect": "test", "known_set": "test"})
    good, bad = content("good😀", "good"), content("bad", "bad")
    with pytest.raises(RuntimeError):
        with derived.content_batch(day, generation) as batch:
            batch.put(good, ["good😀".encode()])
            raise RuntimeError("synthetic abort")
    # A rolled-back identity may be reused with different bytes.
    replacement = content("replacement", "good")
    with derived.content_batch(day, generation) as batch:
        batch.put(replacement, [b"replacement"])
        with pytest.raises(AppError):
            batch.put(bad, [b"wrong"])
        batch.put(bad, [b"bad"])
    ref = derived.publish_revision(day, generation, entities=[{"kind": "test", "id": "x", "data": [replacement, bad]}],
                                   raw_watermarks=raw.get_watermarks([day]))
    opens, original = [], sqlite3.connect
    def counted(*args, **kwargs):
        connection = original(*args, **kwargs)
        if "derived.sqlite" in str(args[0]):
            opens.append(connection)
        return connection
    monkeypatch.setattr(sqlite3, "connect", counted)
    with derived.read_session():
        for _ in range(30):
            assert derived.read_content(day, "good", ref)["text"] == "replacement"
            assert derived.read_entity(day, "test", "x", ref) == [replacement, bad]
        assert len(opens) == 1
        invalid = ref | {"cache_revision": 123456}
        with pytest.raises(AppError):
            derived.validate_ref(day, invalid)
    with pytest.raises(sqlite3.ProgrammingError):
        opens[0].execute("SELECT 1")
    assert derived.read_content(day, "bad", ref)["text"] == "bad"


def test_timeline_staging_releases_its_readers_before_the_day_is_committed(system, monkeypatch):
    from contextlib import contextmanager
    from ccwa.store import derived_io
    from test_timeline_store import publish

    readers, checked = [], []
    open_reader, writer = derived_io.open_reader, derived_io.revision_writer

    def track(*args):
        connection = open_reader(*args)
        readers.append(connection)
        return connection

    @contextmanager
    def inspect(connection, generation, revision, staged):
        with writer(connection, generation, revision, staged):
            if staged is not None:
                assert readers
                for reader in readers:
                    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                        reader.execute("SELECT 1")
                checked.append(generation)
                readers.clear()
            yield

    monkeypatch.setattr(derived_io, "open_reader", track)
    monkeypatch.setattr(derived_io, "revision_writer", inspect)
    first = record(system, stamp=1780185500000000)
    publish(system)
    raw, _, derived, service, _ = system
    day = DayRef(raw.source_id, first.day)
    root = derived.get_generation(day)
    snapshot = service.read("sessions.list", {"client_session_id": "s"})["snapshot_id"]
    record(system, stamp=1780185500000001)
    publish(system)
    assert checked == [root["generation_id"]] * 2
    assert derived.get_snapshot(snapshot)["cache_generation"][0]["generation_ref"] == root
    assert derived.get_generation(day)["cache_revision"] > root["cache_revision"]


def test_48_step_cumulative_histories_publish_with_batch_io(system, monkeypatch):
    # Synthetic Claude header/message shape; no saved private wire content.
    for session in range(8):
        messages = []
        for turn in range(6):
            messages.append({"role": "user", "content": f"session {session} request {turn}"})
            answer = "same synthetic answer"  # repeated response text must not collapse new inputs
            record(system, session=f"synthetic-{session}", stamp=1780185599000000+session*100+turn,
                request={"model": "synthetic", "max_tokens": 32, "messages": list(messages)},
                response={"id": str(uuid4()), "type": "message", "role": "assistant", "model": "synthetic",
                    "content": [{"type": "text", "text": answer}], "stop_reason": "end_turn"})
            messages.append({"role": "assistant", "content": answer})
    counts = {"connections": 0, "commits": 0}
    original = sqlite3.connect
    def counted(*args, **kwargs):
        connection = original(*args, **kwargs)
        if "derived.sqlite" in str(args[0]):
            counts["connections"] += 1
            def trace(sql):
                if sql == "COMMIT":
                    counts["commits"] += 1
            connection.set_trace_callback(trace)
        return connection
    monkeypatch.setattr(sqlite3, "connect", counted)
    raw, artifacts, derived, _, publisher = system
    workers = ReplayWorkers(raw, derived, lambda: None)
    profile = cProfile.Profile()
    started = time.monotonic()
    profile.enable()
    staged = [workers.replay_day(item) for item in raw.get_watermarks()]
    parsed_at = time.monotonic()
    published = publisher.refresh(staged)
    published_at = time.monotonic()
    profile.disable()
    assert published["steps"] == 48
    assert counts["commits"] <= 20, counts
    assert counts["connections"] <= 45, counts
    reads = ReadService(raw, derived, artifacts)
    result = reads.read("steps.list", {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z", "limit": 48})
    assert result["data"]["items"] and all(row["preview"] for row in result["data"]["items"])
    sessions = reads.read("sessions.list", {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"})
    assert len(sessions["data"]["items"]) == 8
    assert all(row["step_count"] == 6 for row in sessions["data"]["items"])
    assert all(row["turn_count"] == 6 for row in sessions["data"]["items"])
    sid = sessions["data"]["items"][0]["session_id"]
    turns = reads.read("sessions.turns", {"_context": {"path": {"id": sid}}})["data"]["items"]
    assert [turn["ordinal"] for turn in turns] == list(range(1, 7))
    assert all(turn["input_preview"] and turn["preview_basis"] == "new_input" and turn["preview_step_id"] for turn in turns)
    graph = reads.read("sessions.timeline", {"_context": {"path": {"id": sid}}})["data"]
    assert len({node["ingest_seq"] for node in graph["nodes"]}) == 6
    assert all(node["input_preview"] and node["preview_basis"] == "new_input" for node in graph["nodes"])
    stream = io.StringIO()
    pstats.Stats(profile, stream=stream).strip_dirs().sort_stats("cumulative").print_stats(18)
    print({"parse_seconds": round(parsed_at-started, 3), "timeline_seconds": round(published_at-parsed_at, 3),
           "query_seconds": round(time.monotonic()-published_at, 3), **counts})
    print(stream.getvalue())


def test_fact_session_matches_existing_reads_and_releases_maintenance_lease(system):
    handle = record(system)
    raw = system[0]
    day = DayRef(raw.source_id, handle.day)
    watermark = raw.get_watermarks([day])[0]["commit_seq"]
    expected = raw.get_exchange(handle.step_id, as_of_commit_seq=watermark, include_arrivals=True)
    wire = list(raw.iter_wire(handle.step_id, "response", watermark))
    with FactReadSession(raw) as facts:
        assert facts.get_exchange(handle.step_id, as_of_commit_seq=watermark, include_arrivals=True) == expected
        assert list(facts.iter_wire(handle.step_id, "response", watermark)) == wire
        with pytest.raises(AppError) as error:
            with raw.maintenance_guard([day]):
                pytest.fail("live read lease must exclude maintenance")
        assert error.value.code == "day_busy"
    assert all(value == 0 for value in raw._read_leases.values())
    with raw.maintenance_guard([day]):
        with FactReadSession(raw) as facts:
            with pytest.raises(AppError) as error:
                facts.get_exchange(handle.step_id)
            assert error.value.code == "day_busy"


def test_descriptor_roles_previews_and_frozen_long_outline_pages(system):
    messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"synthetic message {i} <script>"}
                for i in range(120)]
    handle = record(system, request={"model": "synthetic", "max_tokens": 32, "messages": messages})
    raw, artifacts, derived, _, publisher = system
    workers = ReplayWorkers(raw, derived, lambda: None)
    publisher.refresh([workers.replay_day(item) for item in raw.get_watermarks()])
    reads = ReadService(raw, derived, artifacts)
    params = {"max_bytes": 6000, "limit": 7, "_context": {"path": {"id": handle.step_id}}}
    all_parts, snapshot, first = [], None, None
    while True:
        page = reads.read("steps.get", params)
        assert len(canonical(page)) <= 6000
        assert snapshot in (None, page["snapshot_id"])
        snapshot = page["snapshot_id"]
        first = first or page
        all_parts.extend(page["data"]["parts"])
        for part in page["data"]["parts"]:
            validate_json(descriptor_schema(), part)
            assert part["preview"] is None or len(part["preview"]) <= 160
        if page["next"]["page"] is None:
            break
        cursor = parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]
        params = {"cursor": cursor, "_context": {"path": {"id": handle.step_id}}}
    assert len(all_parts) == 123
    assert len({(p["part_id"], p["field"]) for p in all_parts}) == len(all_parts)
    assert first["data"]["parts"][0]["direction"] == "response"
    requests = [p for p in all_parts if p["direction"] == "request" and p["kind"] == "text"]
    assert {p["message_index"] for p in requests} == set(range(120))
    assert next(p for p in requests if p["message_index"] == 118)["role"] == "user"
    assert not any(p["is_new_input"] for p in requests)  # incomplete head is not a claimed new input
    parameter = next(p for p in all_parts if p["parameter_path"] == "/max_tokens")
    assert parameter["name"] == "max_tokens" and parameter["preview"] == "32"
    assert parameter["role"] is None and parameter["message_index"] is None
