# feature_ids: REC-04, REC-06, SEQ-01, NFR-04
"""Facts arriving while an earlier protocol revision is being parsed."""
import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from ccwa.core.ids import DayRef
from ccwa.query.workers import ReplayWorkers
from ccwa.store.read_session import FactReadSession
from ccwa.store.search import SearchIndex
from test_timeline_incremental import add
from test_timeline_store import system, publish, read


def cycle(worker):
    async def run():
        await worker._cycle(asyncio.get_running_loop())
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker.executor = pool
        asyncio.run(run())


def intercept(worker, monkeypatch, callback):
    seen = []
    original = worker.parse_record
    def parse(current, *args, **kwargs):
        result = original(current, *args, **kwargs)
        seen.append(current["step_id"])
        callback(len(seen))
        return result
    monkeypatch.setattr(worker, "parse_record", parse)
    return seen


@pytest.mark.parametrize("existing", [False, True])
def test_only_one_followup_vector_before_publication(system, monkeypatch, existing):
    raw, _, store, *_ = system
    worker = ReplayWorkers(raw, store, lambda: None)
    if existing:
        add(system, 1)
        publish(system)
        frozen = read(system)
    first = add(system, 2)
    day = DayRef(raw.source_id, first.day)
    before = store.get_generation(day)
    arrivals = []
    def more(index):
        if index <= 2:
            assert store.get_generation(day) == before
            item = add(system, index + 2)
            arrivals.append((item, raw.get_watermarks()[0]["commit_seq"]))
    seen = intercept(worker, monkeypatch, more)
    cycle(worker)
    assert len(arrivals) == 2
    (included, through), (later, final) = arrivals
    assert seen == [first.step_id, included.step_id]
    key = str(raw.source_id), first.day
    assert worker.completed[key] == through < final
    current = store.get_generation(day)
    assert current["raw_watermarks"] == [day.to_dict() | {"commit_seq": through}]
    assert store.read_entity(day, "timeline", included.step_id, current)
    index = SearchIndex(store)
    assert list(index.candidates(day, current, ["unique-message-3"], step_id=included.step_id))
    assert not list(index.candidates(day, current, ["unique-message-4"], step_id=later.step_id))
    cycle(worker)
    cycle(worker)
    assert seen == [first.step_id, included.step_id, later.step_id]
    assert worker.completed[key] == final
    assert worker.health["failed_count"] == 0
    assert read(system)["data"]["items"][0]["step_count"] == 3 + existing
    if existing:
        assert read(system, params={"snapshot_id": frozen["snapshot_id"]})["data"] == frozen["data"]


def test_unconfirmed_followup_does_not_block_the_first_publication(system, monkeypatch):
    raw, _, store, *_ = system
    worker = ReplayWorkers(raw, store, lambda: None)
    first = add(system, 1)
    day = DayRef(raw.source_id, first.day)
    initial = raw.get_watermarks()[0]["commit_seq"]
    seen = intercept(worker, monkeypatch, lambda i: add(system, 2) if i == 1 else None)
    checked = []
    ready = FactReadSession.replay_catalog_ready
    def guard(self, context):
        checked.append(context["commit_seq"][0]["commit_seq"])
        return ready(self, context) and len(checked) != 2
    monkeypatch.setattr(FactReadSession, "replay_catalog_ready", guard)
    cycle(worker)
    latest = raw.get_watermarks()[0]["commit_seq"]
    assert latest > initial and checked == [initial, latest]
    assert seen == [first.step_id]
    assert worker.completed[str(raw.source_id), first.day] == initial
    assert store.get_generation(day)["raw_watermarks"][0]["commit_seq"] == initial
    cycle(worker)
    assert len(seen) == 2 and worker.completed[str(raw.source_id), first.day] == latest
    assert worker.health["failed_count"] == 0


@pytest.mark.parametrize("cancel", [False, True])
def test_followup_failure_keeps_previous_root_and_progress(system, monkeypatch, cancel):
    raw, _, store, *_ = system
    worker = ReplayWorkers(raw, store, lambda: None)
    first = add(system, 1)
    day = DayRef(raw.source_id, first.day)
    cycle(worker)
    before = store.get_generation(day)
    previous = worker.completed.copy()
    add(system, 2)
    def interfere(index):
        if index == 1:
            add(system, 3)
        elif cancel:
            worker.stop.set()
        else:
            raise RuntimeError("synthetic failure during followup")
    seen = intercept(worker, monkeypatch, interfere)
    cycle(worker)
    assert len(seen) == 2
    assert worker.health["failed_count"] == int(not cancel)
    assert store.get_generation(day) == before and worker.completed == previous
    fresh = ReplayWorkers(raw, store, lambda: None)
    cycle(fresh)
    assert read(system)["data"]["items"][0]["step_count"] == 3


def test_explicit_replay_stays_on_requested_vector(system, monkeypatch):
    raw, _, store, *_ = system
    first = add(system, 1)
    worker = ReplayWorkers(raw, store, lambda: None)
    mark = raw.get_watermarks()[0]
    seen = intercept(worker, monkeypatch, lambda _: add(system, 2))
    private = worker.replay_day(mark)
    assert seen == [first.step_id]
    assert private["generation_ref"]["raw_watermarks"] == [mark]
    assert raw.get_watermarks() != [mark]
    worker.discard([private])
