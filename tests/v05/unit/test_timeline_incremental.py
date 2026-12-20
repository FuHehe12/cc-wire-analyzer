# feature_ids: REC-04, REC-06, SEQ-01, APP-04
"""Publication of later timeline revisions must keep every older view intact."""
import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query import timeline_build
from ccwa.query.timeline_workers import TimelinePublisher
from ccwa.query.workers import ReplayWorkers
from ccwa.store.db import opened
from ccwa.store.search import SearchIndex
from test_timeline_store import system, record, publish, read


def add(system, i, session="s"):
    return record(system, stamp=1780185500000000+i, session=session, request={
        "model": "synthetic", "max_tokens": 20,
        "messages": [{"role": "user", "content": f"unique-message-{i}"}]})


def replay(system, day):
    raw, _, store, _, _ = system
    workers = ReplayWorkers(raw, store, lambda: None)
    return workers.replay_day(raw.get_watermarks([day])[0])


def test_append_keeps_earlier_protocol_search_timeline_and_frozen_members(system, monkeypatch):
    raw, _, store, _, publisher = system
    first = add(system, 1)
    unchanged = add(system, 2, "unrelated")
    day = DayRef(raw.source_id, first.day)
    publish(system)
    frozen = read(system)
    old = store.get_generation(day)
    original = store.read_entity(day, "timeline", first.step_id, old)
    second = add(system, 3)
    pending = replay(system, day)
    assert pending["generation_ref"]["generation_id"] == old["generation_id"]
    assert store.get_generation(day) == old
    with monkeypatch.context() as patch:
        patch.setattr(store, "create_generation", lambda *_: pytest.fail("copied unchanged protocol history"))
        patch.setattr(SearchIndex, "publish_many", lambda *_: pytest.fail("rebuilt search a second time"))
        publisher.refresh([pending])
    new = store.get_generation(day)
    assert new["generation_id"] == old["generation_id"]
    assert new["cache_revision"] == pending["generation_ref"]["cache_revision"]+1
    assert store.read_entity(day, "timeline", first.step_id, old) == original
    assert store.read_entity(day, "timeline", first.step_id, new) != original
    with pytest.raises(AppError) as missing:
        store.read_entity(day, "timeline", second.step_id, old)
    assert missing.value.code == "not_found"
    index = SearchIndex(store)
    def matches(root, handle, query):
        return list(index.candidates(day, root, [query], step_id=handle.step_id))
    assert matches(old, first, "unique-message-1") == matches(new, first, "unique-message-1")
    assert matches(new, first, "unique-message-1")
    assert not matches(old, second, "unique-message-3")
    ref = matches(new, second, "unique-message-3")[0]["read_ref"]
    assert store.read_content(day, ref, new)["text"] == "unique-message-3"
    with pytest.raises(AppError) as missing:
        store.read_content(day, ref, old)
    assert missing.value.code == "not_found"
    assert read(system, params={"snapshot_id": frozen["snapshot_id"]})["data"] == frozen["data"]
    assert read(system)["data"]["items"][0]["step_count"] == 2
    with opened(store._path(day), readonly=True) as db:
        assert db.execute("SELECT count(*) FROM entities WHERE kind='protocol'").fetchone()[0] == 3
        assert db.execute("SELECT count(*) FROM entities WHERE kind='timeline' AND entity_id=?",
                          (unchanged.step_id,)).fetchone()[0] == 1
        assert db.execute("PRAGMA foreign_key_check").fetchone() is None


def test_omitted_prior_row_does_not_leave_stale_evidence_or_take_write_lock(system, monkeypatch):
    raw, _, store, _, publisher = system
    first = add(system, 1)
    day = DayRef(raw.source_id, first.day)
    publish(system)
    old = store.get_generation(day)
    add(system, 2)
    pending = replay(system, day)
    original = timeline_build.initial_batches
    def partial(*args):
        for batch in original(*args):
            with opened(store._path(day)) as db:
                db.execute("BEGIN IMMEDIATE")
                db.rollback()
            yield [v for v in batch if v["id"] != first.step_id]
    with monkeypatch.context() as patch:
        patch.setattr(timeline_build, "initial_batches", partial)
        with pytest.raises(AppError) as error:
            publisher.refresh([pending])
    assert error.value.details["reason"] == "incomplete_timeline"
    assert store.get_generation(day) == old
    assert publisher.refresh([pending])["steps"] == 2


def test_append_failure_before_catalog_switch_never_advances_live_roots(system):
    raw, _, store, _, publisher = system
    first = add(system, 1)
    day = DayRef(raw.source_id, first.day)
    publish(system)
    old = store.get_generation(day)
    second = add(system, 2)
    pending = replay(system, day)
    def stop():
        raise RuntimeError("synthetic cancellation")
    with pytest.raises(RuntimeError, match="synthetic cancellation"):
        TimelinePublisher(raw, store, before_publish=stop).refresh([pending])
    assert store.get_generation(day) == old
    with pytest.raises(AppError) as error:
        store.read_entity(day, "timeline", second.step_id, old)
    assert error.value.code == "not_found"
    fresh = replay(system, day)
    assert fresh["generation_ref"]["generation_id"] != old["generation_id"]
    assert publisher.refresh([fresh])["steps"] == 2
    assert read(system)["data"]["items"][0]["step_count"] == 2


def test_unpublished_protocol_without_search_cannot_be_reused(system, monkeypatch):
    raw, _, store, _, publisher = system
    first = add(system, 1)
    day = DayRef(raw.source_id, first.day)
    publish(system)
    old = store.get_generation(day)
    second = add(system, 2)
    def fail(*args):
        raise RuntimeError("synthetic search failure")
    with monkeypatch.context() as patch:
        patch.setattr(SearchIndex, "publish_many", fail)
        with pytest.raises(RuntimeError, match="synthetic search failure"):
            replay(system, day)
    assert store.get_generation(day) == old
    staged = replay(system, day)
    assert staged["generation_ref"]["generation_id"] != old["generation_id"]
    publisher.refresh([staged])
    assert list(SearchIndex(store).candidates(day, store.get_generation(day), ["unique-message-2"], step_id=second.step_id))


def test_many_closed_intervals_force_compaction_and_old_snapshot_still_works(system):
    raw, _, store, _, publisher = system
    first = add(system, 1)
    day = DayRef(raw.source_id, first.day)
    publish(system)
    frozen = read(system)
    root = store.get_generation(day)
    original = store.read_entity(day, "timeline", first.step_id, root)
    generation = root["generation_id"]
    assert not store.can_revise_timeline(day, root, [])
    for _ in range(2):
        assert store.can_revise_timeline(day, root, root["raw_watermarks"])
        root = store.publish_revision(day, generation, raw_watermarks=root["raw_watermarks"],
            entities=[{"kind": "timeline", "id": first.step_id, "data": original}], activate=False)
    assert not store.can_revise_timeline(day, root, root["raw_watermarks"])
    publisher.refresh([day.to_dict() | {"generation_ref": root}])
    assert store.get_generation(day)["generation_id"] != generation
    assert read(system, params={"snapshot_id": frozen["snapshot_id"]})["data"] == frozen["data"]
    assert read(system)["data"] == frozen["data"]


def test_incremental_protocol_reads_changed_exchanges_including_late_response(system, monkeypatch):
    from ccwa.store.raw import RawDay

    raw, _, store, _, publisher = system
    pending = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "headers": [("content-type", "application/json")],
        "started_utc_us": 1780185500000000})
    raw.offer(pending, "request", b'{"model":"synthetic","messages":[{"role":"user","content":"in flight"}]}')
    raw.event(pending, "request_body_end")
    raw.event(pending, "upstream_send_end")
    assert raw.flush()
    for i in range(3):
        add(system, i+1)
    day = DayRef(raw.source_id, pending.day)
    publish(system)
    old = store.get_generation(day)
    assert store.read_entity(day, "protocol", pending.step_id, old)["normalized"]["coverage"]["state"] != "complete"
    raw.event(pending, "response_headers", {"status_code": 200}, headers=(("content-type", "application/json"),))
    raw.offer(pending, "response", b'{"type":"message","content":[{"type":"text","text":"late response"}],')
    assert raw.flush()
    addition = add(system, 4)
    mark = raw.get_watermarks([day])[0]
    raw.offer(pending, "response", b'"role":"assistant","stop_reason":"end_turn"}')
    raw.finish(pending, status_code=200)
    assert raw.flush()
    original = RawDay.record
    visited = []
    def observe(self, eid, *args, **kwargs):
        visited.append(str(eid))
        return original(self, eid, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(RawDay, "record", observe)
        staged = ReplayWorkers(raw, store, lambda: None).replay_day(mark)
    assert sorted(visited) == sorted(str(h.key.exchange_id) for h in (pending, addition))
    assert publisher.refresh([staged])["steps"] == 5
    partial = store.get_generation(day)
    assert store.read_entity(day, "protocol", pending.step_id, partial)["normalized"]["coverage"]["state"] != "complete"
    visited.clear()
    with monkeypatch.context() as patch:
        patch.setattr(RawDay, "record", observe)
        staged = replay(system, day)
    assert visited == [str(pending.key.exchange_id)]
    publisher.refresh([staged])
    new = store.get_generation(day)
    assert store.read_entity(day, "protocol", pending.step_id, new)["normalized"]["coverage"]["state"] == "complete"
    assert store.read_entity(day, "protocol", pending.step_id, partial)["normalized"]["coverage"]["state"] != "complete"
    index = SearchIndex(store)
    assert list(index.candidates(day, new, ["late response"], step_id=pending.step_id))
    assert not list(index.candidates(day, old, ["late response"], step_id=pending.step_id))
    assert index.indexed_parts(day, old, step_id=pending.step_id, zones=["response.text"]) == 0
    assert index.indexed_parts(day, new, step_id=pending.step_id, zones=["response.text"]) == 1

    # An older program can update this step without publishing its new summary.
    with opened(store._path(day)) as db:
        key = new["generation_id"], pending.step_id
        removed = db.execute("""DELETE FROM search_steps WHERE generation_id=? AND step_id=? AND revision=(
            SELECT max(revision) FROM search_steps WHERE generation_id=? AND step_id=?)""",
            key*2)
        assert removed.rowcount == 1
        assert db.execute("SELECT 1 FROM search_steps WHERE generation_id=? AND step_id=?", key).fetchone()
    index = SearchIndex(store)
    assert index.indexed_parts(day, new, step_id=pending.step_id, zones=["response.text"]) == 1
    assert list(index.candidates(day, new, ["late response"], step_id=pending.step_id))


def test_chat_usage_is_frozen_at_publication_even_after_the_response_is_saved(system):
    from ccwa.query.reads import ReadService

    raw, artifacts, store = system[:3]
    reads = ReadService(raw, store, artifacts)
    period = {"since": "2026-05-30T00:00:00Z", "until": "2026-06-01T00:00:00Z"}
    handle = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/chat/completions",
        "upstream_safe": "https://api.z.ai", "headers": [("content-type", "application/json")],
        "started_utc_us": 1780185500000000})
    raw.offer(handle, "request", b'{"model":"synthetic","messages":[{"role":"user","content":"sum"}],"stream":false}')
    raw.event(handle, "request_body_end")
    raw.event(handle, "upstream_send_end")
    assert raw.flush()
    publish(system)
    sending = reads.read("steps.list", period)
    row, = sending["data"]["items"]
    assert (row["status"], row["capture_state"]) == ("pending", "recording")

    response = (b'{"choices":[{"index":0,"message":{"role":"assistant","content":"3"},"finish_reason":"stop"}],'
                b'"usage":{"prompt_tokens":10,"completion_tokens":4,"completion_tokens_details":{"reasoning_tokens":2}}}')
    raw.event(handle, "response_headers", {"status_code": 200}, headers=(("content-type", "application/json"),))
    raw.offer(handle, "response", response)
    raw.finish(handle, status_code=200)
    assert raw.flush()
    assert raw.read_raw(handle.step_id, "response").bytes == response
    saved = reads.read("steps.list", period)
    row, = saved["data"]["items"]
    assert (row["status"], row["capture_state"], row["parse_state"]) == ("unknown", "complete", "partial")
    keys = ("input_total", "output", "reasoning")
    assert all(row["usage"][key] is None for key in keys)

    publish(system)
    current, = reads.read("steps.list", period)["data"]["items"]
    assert current["step_id"] == handle.step_id and current["status"] == "ok"
    assert current["parse_state"] == "complete"
    assert [current["usage"][key] for key in keys] == [10, 4, 2]
    for earlier in (sending, saved):
        again = reads.read("steps.list", {"snapshot_id": earlier["snapshot_id"]})
        assert again["data"] == earlier["data"]
