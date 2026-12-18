"""Publication failures, management rebuilds and large synthetic index ranges."""
import json
from uuid import uuid4
import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.jobs import JobManager
from ccwa.query.workers import ReplayWorkers
from ccwa.query.timeline_workers import TimelinePublisher
from ccwa.timeline.context import prefix_digests
from ccwa.timeline.content import fingerprint
from ccwa.timeline.graph import check_relations
from ccwa.timeline.tools import ancestry_lookup
from ccwa.timeline.types import ContextCandidates, Relation, ObjectRef
from test_timeline_store import system, record, publish, read


def test_failed_later_day_reclaims_private_generations_and_keeps_all_old_roots(system):
    record(system)
    record(system, stamp=1780271999999999)
    publish(system)
    days = [DayRef(item["source_id"], item["day"]) for item in system[0].get_days()]
    before = [system[2].get_generation(day) for day in days]
    output = []
    def fail(day, ref, entities):
        output.append((day, ref))
        if len(output) == 2:
            raise RuntimeError("synthetic index failure")
    publisher = TimelinePublisher(system[0], system[2], rebuild_extra=fail)
    with pytest.raises(RuntimeError):
        publisher.refresh()
    assert [system[2].get_generation(day) for day in days] == before
    for day, ref in output:
        with pytest.raises(AppError):
            system[2].validate_ref(day, ref)


def test_management_rebuild_uses_common_job_and_atomic_timeline_root(system):
    handle = record(system)
    publish(system)
    workers = ReplayWorkers(system[0], system[2], lambda: None)
    jobs = JobManager(system[1])
    jobs.register("ui.storage.rebuild", lambda job, args: workers.rebuild(
        [DayRef(args["source_id"], day) for day in args["dates"]], job),
        phases=("validate", "process", "publish"), recoverable=True, validate_retry=workers.validate_rebuild)
    jobs.start()
    try:
        args = {"source_id": str(system[0].source_id), "dates": [handle.day]}
        reservation = system[1].idem_begin("ui", "ui.storage.rebuild", str(uuid4()), args)
        before = system[2].get_generation(DayRef(system[0].source_id, handle.day))
        pending = jobs.submit(reservation, args_safe=args)
        assert jobs.wait_idle(30)
        finished = jobs.get(pending["job_id"])
        assert finished["state"] == "succeeded", finished
        after = system[2].get_generation(DayRef(system[0].source_id, handle.day))
        assert after["generation_id"] != before["generation_id"]
        part = next(p for p in system[1].list_job_parts(pending["job_id"]) if p["part_no"] == 1)
        staged = json.loads(part["result_ref_json"])["root"]["generation_ref"]
        assert after["generation_id"] == staged["generation_id"]
        assert after["cache_revision"] == staged["cache_revision"] + 1
        assert finished["result_ref"]["steps"] == 1
        assert read(system)["data"]["items"][0]["step_count"] == 1
        assert not workers.publication_lock.locked()
    finally:
        jobs.close()


def test_private_protocol_staging_leaves_live_root_unchanged(system):
    handle = record(system)
    publish(system)
    day = DayRef(system[0].source_id, handle.day)
    old = system[2].get_generation(day)
    record(system)
    workers = ReplayWorkers(system[0], system[2], lambda: None)
    staged = workers.replay_day(system[0].get_watermarks([day])[0])
    assert staged["generation_ref"] != old
    assert system[2].get_generation(day) == old
    workers.timeline.refresh([staged])
    assert read(system)["data"]["items"][0]["step_count"] == 2


def test_prefix_hash_matches_canonical_spelling_and_large_acyclic_chain():
    values = [{"role": "user", "parts": ["中😀", index, None]} for index in range(1000)]
    hashes = list(prefix_digests(values))
    for index in (0, 10, 500, 999):
        assert hashes[index] == fingerprint(values[:index+1])
    contexts = {str(i): ContextCandidates(str(i), (str(i-1),) if i else (), (), (), None if i else "initial_input", 0, 0, 0)
                for i in range(12001)}
    ancestor = ancestry_lookup(contexts)
    assert ancestor("0", "12000") and not ancestor("12000", "0") and not ancestor("500", "500")
    edges = [Relation(str(i), "context", ObjectRef("step", str(i)), ObjectRef("step", str(i+1)), "inferred", ())
             for i in range(12000)]
    assert all(edge.state == "accepted" for edge in check_relations(edges))
    cycle = Relation("cycle", "context", ObjectRef("step", "12000"), ObjectRef("step", "0"), "reported", ())
    assert all(edge.state == "conflict" for edge in check_relations(edges+[cycle]))


def test_query_scan_crosses_10000_with_bounded_input_batches(system, monkeypatch):
    handle = record(system)
    publish(system)
    service = system[3]
    context, scope, _, _, _, _ = service.context("sessions.list", {"client_session_id": "s"})
    saved = system[0].get_exchange(handle.step_id)
    row, predicate, normalized, generation = service.reads.project(saved, context)
    item = service.entity(saved, context)
    total, batch_sizes = 10005, []
    def page(ctx, limit=100, before_ingest_seq=None):
        end = total+1 if before_ingest_seq is None else before_ingest_seq
        numbers = list(range(end-1, max(0, end-1-limit), -1))
        batch_sizes.append(len(numbers))
        return [saved | {"ingest_seq": number} for number in numbers]
    monkeypatch.setattr("ccwa.query.timeline_service.read_records", lambda raw, *args, **kw: page(*args, **kw))
    monkeypatch.setattr(service.reads, "project", lambda saved, ctx, compact=False, **kwargs: (row | {"ingest_seq": saved["ingest_seq"]}, dict(predicate), normalized, generation))
    monkeypatch.setattr(service, "entity", lambda saved, ctx: item)
    entries, stats = service.collect(context, scope)
    assert len(entries) == total and stats["selected"] == total and stats["complete"]
    assert max(batch_sizes) == 100 and len(batch_sizes) > 100


def test_cross_batch_context_and_cancelled_output_resume_old_inputs(system, monkeypatch):
    from ccwa.timeline import indexed_context
    from ccwa.query.timeline_workers import rebuild_search
    import ccwa.query.timeline_build as build
    monkeypatch.setattr(build, "BATCH_SIZE", 2)
    messages, handles = [], []
    for number in range(5):
        messages.append({"role":"user","content":f"new request {number}"})
        handles.append(record(system, stamp=1780185599000000+number,
            request={"model":"synthetic","max_tokens":20,"messages":list(messages)}))
        messages.append({"role":"assistant","content":"answer"})
    publish(system)
    day = DayRef(system[0].source_id, handles[0].day)
    before = system[2].get_generation(day)
    for previous, current in zip(handles, handles[1:]):
        item = system[2].read_entity(day, "timeline", current.step_id, before)
        assert item["context"]["predecessors"] == [previous.step_id]
        assert any(edge["from_ref"]["id"] == previous.step_id for edge in item["edges"])
    flushed = []
    def extra(day, ref, entities):
        rebuild_search(system[2], day, ref, entities)
        flushed.append(ref)
    cancelled = TimelinePublisher(system[0], system[2], checkpoint=lambda: not flushed, rebuild_extra=extra)
    with pytest.raises(AppError):
        cancelled.refresh()
    assert system[2].get_generation(day) == before
    with pytest.raises(AppError):
        system[2].validate_ref(day, flushed[0])
    monkeypatch.setattr(indexed_context, "prepare", lambda *a: pytest.fail("completed input index must resume"))
    output = TimelinePublisher(system[0], system[2]).refresh()
    assert output["steps"] == 5 and system[2].get_generation(day) != before


def test_first_timeline_reuses_staging_without_changing_earlier_view(system):
    raw, _, store, _, publisher = system
    handle = record(system)
    day = DayRef(raw.source_id, handle.day)
    workers = ReplayWorkers(raw, store, lambda: None)
    staged = workers.replay_day(raw.get_watermarks([day])[0])
    root = staged["generation_ref"]
    info = store.generation_info(day, root)
    result = publisher.refresh([staged])
    current = result["roots"][0]["generation_ref"]
    assert current["generation_id"] == root["generation_id"]
    assert current["cache_revision"] == root["cache_revision"] + 1
    assert store.generation_info(day, root) == info
    assert store.read_entity(day, "protocol", handle.step_id, root) == store.read_entity(day, "protocol", handle.step_id, current)
    with pytest.raises(AppError) as error:
        store.read_entity(day, "timeline", handle.step_id, root)
    assert error.value.code == "not_found"
    store.require_capability(day, "timeline", current)
    workers.discard([staged])
    assert store.get_generation(day) == current
    assert store.read_entity(day, "timeline", handle.step_id, current)["step_id"] == handle.step_id


def test_partial_private_timeline_cannot_publish_and_retries_same_input(system, monkeypatch):
    from ccwa.query import timeline_build
    raw, _, store, _, publisher = system
    first = record(system)
    record(system)
    day = DayRef(raw.source_id, first.day)
    staged = ReplayWorkers(raw, store, lambda: None).replay_day(raw.get_watermarks([day])[0])
    root = staged["generation_ref"]
    monkeypatch.setattr(timeline_build, "BATCH_SIZE", 1)
    original = timeline_build.initial_batches
    def partial(*args):
        yield next(original(*args))
    with monkeypatch.context() as patch:
        patch.setattr(timeline_build, "initial_batches", partial)
        with pytest.raises(AppError) as error:
            publisher.refresh([staged])
        assert error.value.details["reason"] == "incomplete_timeline"
    assert store.get_generation(day) is None and store.can_extend_protocol(day, root)
    publisher.refresh([staged])
    assert store.get_generation(day)["cache_revision"] == root["cache_revision"]+1


def test_private_rebuild_reuses_search_and_protects_both_prior_revisions(system, monkeypatch):
    from ccwa.store.search import SearchIndex
    raw, _, store, _, publisher = system
    first = record(system)
    day = DayRef(raw.source_id, first.day)
    publish(system)
    old = store.get_generation(day)
    frozen = read(system)
    second = record(system)
    workers = ReplayWorkers(raw, store, lambda: None)
    staged = workers.replay_day(raw.get_watermarks([day])[0], force=True)
    root = staged["generation_ref"]
    info = store.generation_info(day, root)
    assert root["generation_id"] != old["generation_id"]
    assert store.get_generation(day) == old
    with monkeypatch.context() as patch:
        patch.setattr(store, "create_generation", lambda *a: pytest.fail("third generation"))
        patch.setattr(publisher, "rebuild_extra", lambda *a: pytest.fail("search recopied"))
        result = publisher.refresh([staged])
    new = result["roots"][0]["generation_ref"]
    assert new["generation_id"] == root["generation_id"]
    assert new["cache_revision"] == root["cache_revision"] + 1
    workers.discard([staged])
    assert store.generation_info(day, root) == info
    assert store.get_generation(day) == new
    assert read(system, params={"snapshot_id": frozen["snapshot_id"]})["data"] == frozen["data"]
    assert read(system)["data"]["items"][0]["step_count"] == 2
    search = SearchIndex(store)
    assert not list(search.candidates(day, old, ["hello"], step_id=second.step_id))
    assert list(search.candidates(day, new, ["hello"], step_id=second.step_id))
    with pytest.raises(AppError) as error:
        store.read_entity(day, "timeline", second.step_id, root)
    assert error.value.code == "not_found"


def test_private_rebuild_preparation_rejects_a_competing_publication(system, monkeypatch):
    raw, _, store, _, publisher = system
    handle = record(system)
    day = DayRef(raw.source_id, handle.day)
    publish(system)
    workers = ReplayWorkers(raw, store, lambda: None)
    mark, = raw.get_watermarks([day])
    staged = workers.replay_day(mark, force=True)
    newer = workers.replay_day(mark, force=True)
    original = store.extend_protocol
    def compete(*args, **kwargs):
        store.publish_roots([newer])
        return original(*args, **kwargs)
    monkeypatch.setattr(store, "extend_protocol", compete)
    with pytest.raises(AppError) as error:
        publisher.refresh([staged])
    assert error.value.code == "revision_conflict"
    assert store.get_generation(day) == newer["generation_ref"]
    assert store.can_extend_protocol(day, staged["generation_ref"])
    workers.discard([staged])


def test_first_publish_failure_keeps_input_reusable_without_exposing_an_unpublished_timeline(system):
    raw, _, store, _, publisher = system
    handle = record(system)
    day = DayRef(raw.source_id, handle.day)
    staged = ReplayWorkers(raw, store, lambda: None).replay_day(raw.get_watermarks([day])[0])
    root = staged["generation_ref"]
    def cancel():
        raise RuntimeError("synthetic before switch")
    with pytest.raises(RuntimeError):
        TimelinePublisher(raw, store, before_publish=cancel).refresh([staged])
    assert store.get_generation(day) is None
    assert "timeline" not in store.generation_info(day, root)["capabilities"]
    publisher.refresh([staged])
    assert store.get_generation(day)["generation_id"] != root["generation_id"]


def test_initial_encoding_does_not_hold_day_write_lock(system, monkeypatch):
    from ccwa.query import timeline_build
    raw, _, store, _, publisher = system
    first = record(system)
    record(system)
    day = DayRef(raw.source_id, first.day)
    staged = ReplayWorkers(raw, store, lambda: None).replay_day(raw.get_watermarks([day])[0])
    root = staged["generation_ref"]
    versions = store.generation_info(day, root)["versions"]
    original = timeline_build.initial_batches
    monkeypatch.setattr(timeline_build, "BATCH_SIZE", 1)
    writes = []
    def competing_writer(*args):
        batches = original(*args)
        yield next(batches)
        writes.append(store.create_generation(day, versions))
        yield from batches
    monkeypatch.setattr(timeline_build, "initial_batches", competing_writer)
    publisher.refresh([staged])
    assert len(writes) == 1
    assert store.get_generation(day)["generation_id"] == root["generation_id"]


def test_reused_content_checks_identity_even_for_empty_values(system):
    from ccwa.query.projections import refs
    raw, _, store, _, _ = system
    first = record(system, request={"model": "synthetic", "max_tokens": 20, "system": "",
                                   "messages": [{"role": "user", "content": "hello"}]})
    day = DayRef(raw.source_id, first.day)
    root = ReplayWorkers(raw, store, lambda: None).replay_day(raw.get_watermarks([day])[0])["generation_ref"]
    values = list(refs(store.read_entity(day, "protocol", first.step_id, root)))
    empty = next(value for value in values if value["utf8_bytes"] == 0)
    store.verify_contents(day, root, values, lambda: None)
    with pytest.raises(AppError) as error:
        store.verify_contents(day, root, [empty | {"part_id": "wrong"}], lambda: None)
    assert error.value.code == "integrity_failed"


def test_reference_walk_keeps_nested_positions_and_skips_scalar_calls(monkeypatch):
    from ccwa.query import projections
    first = {"read_ref": "r1", "part_id": "p1", "field": "text", "utf8_bytes": 0, "content_hash": "h"}
    second = first | {"read_ref": "r2", "part_id": "p2"}
    meta = first | {"read_ref": "r3", "part_id": "m"}
    # A partial lookalike can still have real descendants. A complete
    # reference is a leaf, even if it has extra metadata.
    leaf = first | {"extra": {"ignored": second}}
    payload = {"read_ref": "incomplete", "nested": [leaf, {"value": [second, leaf]}]}
    parts = [{"payload": payload}, {"payload": [second]}]
    tree = {"parts": parts, "paths": [[i, i+1, "response", None, False] for i in range(256)], "meta": meta}
    walk = projections.refs
    scalar_calls = 0
    def counted(value):
        nonlocal scalar_calls
        if not isinstance(value, (dict, list)):
            scalar_calls += 1
        return walk(value)
    monkeypatch.setattr(projections, "refs", counted)
    assert list(walk(tree)) == [leaf, second, leaf, second, meta]
    assert projections.part_index(tree) == [
        {"part": parts[0], "ref": leaf}, {"part": parts[0], "ref": second},
        {"part": {"part_id": "m", "kind": "metadata", "source_refs": []}, "ref": meta}]
    assert scalar_calls == 0
