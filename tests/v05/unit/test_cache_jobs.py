"""Cold queries actually rebuild from synthetic facts using common JobManager."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.jobs import JobManager
from ccwa.query.reads import ReadService
from ccwa.query.workers import ReplayWorkers
from ccwa.query.jobs import JobCancelled
from test_timeline_store import system, record, publish


def two_cold_days(system):
    a = record(system)
    b = record(system, stamp=1780271999999999)
    publish(system)
    days = [DayRef(system[0].source_id, handle.day) for handle in (a, b)]
    for day in days:
        system[2].cache.evict(system[0], day)
    return (a, b), days


def test_restart_polls_no_cold_database_and_does_not_rebuild(system, monkeypatch):
    two_cold_days(system)
    raw, _, store = system[:3]
    worker = ReplayWorkers(raw, store, lambda: None, cache_days=lambda: 0)
    def watermark(days=None):
        assert days == [], "must not open historical raw databases"
        return []
    monkeypatch.setattr(raw, "get_watermarks", watermark)
    monkeypatch.setattr(worker, "replay_day", lambda *a: pytest.fail("cold history replayed"))
    async def cycle():
        await worker._cycle(asyncio.get_running_loop())
    asyncio.run(cycle())
    assert not worker.completed


@pytest.mark.parametrize("keep_other_day", [False, True])
def test_recreated_day_with_the_same_commit_number_is_replayed(system, monkeypatch, keep_other_day):
    from ccwa.store.bundle import BundleManager
    from test_timeline_store import read

    raw, artifacts, store = system[:3]
    worker = ReplayWorkers(raw, store, lambda: None, cache_days=lambda: 0)
    bundles = BundleManager(raw, artifacts)

    async def cycle():
        await worker._cycle(asyncio.get_running_loop())

    def add(session, index, **options):
        # Queue one full exchange per commit so both databases end at the same sequence.
        with raw._condition:
            return record(system, session=session, stamp=1780185500000000+index, **options)

    old = add("old", 0)
    add("old", 1)
    if keep_other_day:
        record(system, session="other", stamp=1780271999999999)
    ref = DayRef(raw.source_id, old.day)
    asyncio.run(cycle())
    before = raw.get_watermarks([ref])
    assert store.get_generation(ref) and read(system, params={"client_session_id": "old"})["data"]["items"]
    preview = bundles.preview_delete([ref])
    bundles.confirm_delete(preview["preview_token"])
    assert store.get_generation(ref) is None

    call = {"type": "tool_use", "id": "fresh", "name": "Read", "input": {"file_path": "new.txt"}}
    first = add("new", 0, response={"id": "message", "type": "message", "role": "assistant",
        "model": "synthetic", "content": [call], "stop_reason": "tool_use"})
    add("new", 1, request={"model": "synthetic", "max_tokens": 20, "messages": [
        {"role": "user", "content": "hello"}, {"role": "assistant", "content": [call]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "fresh", "content": "new"}]}]})
    assert raw.get_watermarks([ref]) == before
    asyncio.run(cycle())
    assert store.get_generation(ref) is not None
    assert not read(system, params={"client_session_id": "old"})["data"]["items"]
    assert read(system, params={"client_session_id": "new"})["data"]["items"][0]["step_count"] == 2
    calls = read(system, "tools.list", {"client_session_id": "new"})["data"]["items"]
    assert len(calls) == 1 and calls[0]["step_id"] == first.step_id and calls[0]["visible_result_count"] == 1
    monkeypatch.setattr(worker, "replay_day", lambda *a: pytest.fail("unchanged day replayed"))
    asyncio.run(cycle())
    assert worker.health["failed_count"] == 0


def test_object_read_rebuilds_one_day_and_full_timeline_waits_for_history(system):
    (a, b), days = two_cold_days(system)
    raw, artifacts, store = system[:3]
    jobs = JobManager(artifacts)
    worker = ReplayWorkers(raw, store, lambda: None, jobs=jobs, cache_days=lambda: 0)
    query = ReadService(raw, store, artifacts)
    jobs.start()
    try:
        with pytest.raises(AppError) as exc:
            query.read("steps.get", {"_context": {"path": {"id": a.step_id}}})
        assert exc.value.code == "busy" and exc.value.details["reason"] == "cache_rebuilding"
        assert jobs.wait_idle(30)
        assert jobs.get(exc.value.details["job_id"])["state"] == "succeeded"
        assert store.get_generation(days[0]) is not None and store.get_generation(days[1]) is None
        page = query.read("steps.get", {"_context": {"path": {"id": a.step_id}}})
        assert not page["data"]["pending"]
        assert page["data"]["step"]["membership"] == "not_computed"
        with pytest.raises(AppError) as exc:
            query.read("sessions.list", {"client_session_id": "s"})
        assert exc.value.details["required_capabilities"] == ["timeline"]
        assert jobs.wait_idle(30)
        assert jobs.get(exc.value.details["job_id"])["state"] == "succeeded"
        result = query.read("sessions.list", {"client_session_id": "s"})
        assert result["data"]["items"][0]["step_count"] == 2
        assert len(result["data"]["items"][0]["coverage"]["days"]) == 2
    finally:
        jobs.close()


def test_late_protocol_rebuild_preserves_a_newer_complete_timeline(system):
    from uuid import uuid4
    _, days = two_cold_days(system)
    raw, artifacts, store = system[:3]
    jobs = JobManager(artifacts)
    workers = ReplayWorkers(raw, store, lambda: None, jobs=jobs)
    # The request query saw a cold day. The session query won the publication lock.
    args = {"days": [days[0].to_dict()], "timeline": False}
    reservation = artifacts.idem_begin("shared", workers.cache_jobs.OPERATION, str(uuid4()), args)
    publish(system)
    roots = [store.get_generation(day) for day in days]
    source = {str(raw.source_id)}
    assert store.cache.timeline_ready(source)
    jobs.start()
    try:
        late = jobs.submit(reservation, args_safe=args, object_ref={"type": "cache"})
        assert jobs.wait_idle(30)
        assert jobs.get(late["job_id"])["state"] == "succeeded"
        assert store.cache.timeline_ready(source)
        assert [store.get_generation(day) for day in days] == roots
        sessions = ReadService(raw, store, artifacts).read("sessions.list", {"client_session_id": "s"})
        assert sessions["data"]["items"][0]["step_count"] == 2
        assert not jobs.busy()
    finally:
        jobs.close()


def test_queued_protocol_batch_still_rebuilds_missing_and_outdated_days(system):
    from unittest.mock import Mock
    raw, _, store = system[:3]
    stamps = [1780185599999999, 1780271999999999, 1780358399999999]
    days = [DayRef(raw.source_id, record(system, stamp=stamp).day) for stamp in stamps]
    publish(system)
    first = store.get_generation(days[0])
    assert store.cache.evict(raw, days[1])
    record(system, stamp=stamps[2])
    worker = ReplayWorkers(raw, store, lambda: None)
    job = Mock()
    job.parts.return_value = []
    result = worker.rebuild(days, job, timeline=False)
    assert store.get_generation(days[0]) == first
    assert {root["day"] for root in result["roots"]} == {day.day.isoformat() for day in days[1:]}
    for day in days[1:]:
        assert store.get_generation(day)["raw_watermarks"] == raw.get_watermarks([day])


def test_new_hot_day_can_publish_without_warming_unrelated_cold_history(system):
    _, days = two_cold_days(system)
    raw, _, store = system[:3]
    handle = record(system, stamp=1780358399999999)
    hot = DayRef(raw.source_id, handle.day)
    worker = ReplayWorkers(raw, store, lambda: None, cache_days=lambda: 0)
    async def cycle():
        with ThreadPoolExecutor(max_workers=2) as worker.executor:
            await worker._cycle(asyncio.get_running_loop())
    asyncio.run(cycle())
    assert all(store.get_generation(day) is None for day in days)
    assert store.get_generation(hot) is not None
    context = store.freeze({}, "steps.list", "ingest_seq_desc", [hot])
    assert "protocol" in context["capabilities"] and "timeline" not in context["capabilities"]
    assert worker.health["failed_count"] == 0


def test_cancel_during_first_day_keeps_cache_cold_and_releases_scheduler(system, monkeypatch):
    _, days = two_cold_days(system)
    worker = ReplayWorkers(system[0], system[2], lambda: None, cache_days=lambda: 0)
    class Cancel:
        checks = 0
        def checkpoint(self, *args, **kwargs):
            self.checks += 1
            if self.checks == 2:
                raise JobCancelled()
        def parts(self):
            return []
        def save_part(self, *args):
            pass
    monkeypatch.setattr(worker, "parse_record", lambda *a, **kw: pytest.fail("cancel must precede body parse"))
    with pytest.raises(JobCancelled):
        worker.rebuild(days, Cancel(), timeline=False)
    assert not worker.publication_lock.locked()
    assert all(system[2].get_generation(day) is None for day in days)


def test_failed_rebuild_is_retryable_without_replacing_live_root(system, monkeypatch):
    (a, _), days = two_cold_days(system)
    raw, artifacts, store = system[:3]
    worker = ReplayWorkers(raw, store, lambda: None)
    live = worker.replay_day(raw.get_watermarks([days[0]])[0])
    store.publish_roots([live])
    jobs = JobManager(artifacts)
    worker = ReplayWorkers(raw, store, lambda: None, jobs=jobs, cache_days=lambda: 0)
    query = ReadService(raw, store, artifacts)
    jobs.start()
    try:
        original = worker.replay_day
        def failure(*args, **kwargs):
            raise AppError("storage_unavailable")
        monkeypatch.setattr(worker, "replay_day", failure)
        with pytest.raises(AppError) as exc:
            query.read("sessions.list", {"client_session_id": "s"})
        assert jobs.wait_idle(30)
        job = jobs.get(exc.value.details["job_id"])
        assert job["state"] == "failed"
        assert store.get_generation(days[0]) == live["generation_ref"]
        assert store.get_generation(days[1]) is None
        monkeypatch.setattr(worker, "replay_day", original)
        jobs.retry(job["job_id"], expected_revision=job["revision"])
        assert jobs.wait_idle(30)
        assert jobs.get(job["job_id"])["state"] == "succeeded"
        assert query.read("sessions.list", {"client_session_id": "s"})["data"]["items"][0]["step_count"] == 2
    finally:
        jobs.close()


def test_hot_increment_drops_cold_timeline_dependency_vector(system):
    a = record(system)
    b = record(system, stamp=1780271999999999)
    publish(system)
    raw, _, store = system[:3]
    cold, hot = [DayRef(raw.source_id, h.day) for h in (a, b)]
    store.cache.evict(raw, cold)
    record(system, stamp=1780271999999999, session="new")
    worker = ReplayWorkers(raw, store, lambda: None)
    staged = worker.replay_day(raw.get_watermarks([hot])[0])
    assert staged["generation_ref"]["raw_watermarks"] == raw.get_watermarks([hot])
    assert store.generation_info(hot, staged["generation_ref"])["capabilities"] == ["protocol", "search"]
    worker.publish_available([staged])
    assert store.get_generation(cold) is None


def test_raw_deletion_invalidates_dependent_timeline_without_blocking_next_replay(system):
    from ccwa.store.bundle import BundleManager
    a = record(system)
    b = record(system, stamp=1780271999999999)
    publish(system)
    raw, artifacts, store = system[:3]
    removed, kept = [DayRef(raw.source_id, h.day) for h in (a, b)]
    snapshot = store.freeze({}, "steps.list", "ingest_seq_desc", [kept])
    bundles = BundleManager(raw, artifacts)
    preview = bundles.preview_delete([removed])
    bundles.confirm_delete(preview["preview_token"])
    assert not store.cache.timeline_ready({str(raw.source_id)})
    with pytest.raises(AppError) as exc:
        store.get_snapshot(snapshot["snapshot_id"])
    assert exc.value.code == "cursor_expired"
    record(system, stamp=1780271999999999, session="next")
    worker = ReplayWorkers(raw, store, lambda: None)
    staged = worker.replay_day(raw.get_watermarks([kept])[0])
    worker.publish_available([staged])
    assert store.cache.timeline_ready({str(raw.source_id)})
    assert all(v["day"] == kept.day.isoformat() for v in store.get_generation(kept)["raw_watermarks"])


def test_eviction_and_demand_rebuild_preserve_every_part_and_conversation(system):
    import hashlib
    raw, artifacts, store = system[:3]
    first = {"role":"user", "content":"检查起点 😀 e\u0301"}
    call = {"type":"tool_use", "id":"read-one", "name":"Read", "input":{"path":"synthetic.txt"}}
    result = {"role":"user", "content":[{"type":"tool_result", "tool_use_id":"read-one", "content":"中间工具结果 👨‍👩‍👧‍👦"}]}
    history = [first, {"role":"assistant", "content":[call]}, result]
    final_history = history + [{"role":"assistant", "content":"已核对"}, {"role":"user", "content":"再检查尾部"}]
    handles = [record(system, request={"model":"synthetic", "messages":[first]},
        response={"type":"message", "role":"assistant", "content":[call], "stop_reason":"tool_use"}),
        record(system, stamp=1780185600000001, request={"model":"synthetic", "messages":history}),
        record(system, stamp=1780185600000002, request={"model":"synthetic", "messages":final_history})]
    publish(system)
    query = ReadService(raw, store, artifacts)
    leases = set()
    def read(operation, params):
        value = query.read(operation, params)
        if value.get("snapshot_id"):
            leases.add(value["snapshot_id"])
        return value
    def inspect():
        values = []
        for handle in handles:
            outline = read("steps.get", {"_context":{"path":{"id":handle.step_id}}})
            assert not outline["data"]["pending"]
            parts = []
            for part in outline["data"]["parts"]:
                page = read("steps.part", {"snapshot_id":outline["snapshot_id"], "field":part["field"],
                    "_context":{"path":{"id":handle.step_id, "part":part["part_id"]}}})
                assert not page["truncated"]
                parts.append(({key:part.get(key) for key in ("direction","role","kind","field","visibility","unicode_chars")},page["data"]["text"]))
            wire = {direction:hashlib.sha256(raw.read_raw(handle.step_id,direction).bytes).hexdigest() for direction in ("request","response")}
            values.append((outline["data"]["step"]["session_id"],parts,wire))
        sessions = read("sessions.list", {"client_session_id":"s"})["data"]["items"]
        assert len(sessions) == 1 and sessions[0]["step_count"] == 3
        assert sessions[0]["turn_count"] == 2
        return values, [{key:item.get(key) for key in ("session_id","step_count","turn_count","client_session_id")} for item in sessions]
    before = inspect()
    for lease in leases:
        store.release_snapshot(lease)
    leases.clear()
    days = {DayRef(raw.source_id, handle.day) for handle in handles}
    for day in days:
        assert store.cache.evict(raw,day)
        assert store.get_generation(day) is None
    jobs = JobManager(artifacts)
    worker = ReplayWorkers(raw,store,lambda:None,jobs=jobs,cache_days=lambda:0)
    jobs.start()
    try:
        with pytest.raises(AppError) as caught:
            read("sessions.list", {"client_session_id":"s"})
        assert caught.value.details["reason"] == "cache_rebuilding"
        assert jobs.wait_idle(30)
        assert jobs.get(caught.value.details["job_id"])["state"] == "succeeded"
        assert inspect() == before
        assert all(store.get_generation(day) is not None for day in days)
    finally:
        for lease in leases:
            store.release_snapshot(lease)
        jobs.close()
