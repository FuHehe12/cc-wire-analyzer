# feature_ids: REC-04, PRO-01, PRO-03, SEQ-04, NFR-04
"""Raw commit precedes catalog visibility."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.reads import ReadService
from ccwa.query.workers import ReplayWorkers
from ccwa.store.read_session import FactReadSession
from test_timeline_store import system, record, publish


@pytest.mark.parametrize('existing_count', [0, 1], ids=['first-record', 'last-record'])
def test_raw_commit_before_catalog_confirmation_remains_pending(system, existing_count):
    raw, artifacts, derived, *_ = system
    for _ in range(existing_count):
        record(system)
    if existing_count:
        publish(system)
    reads = ReadService(raw, derived, artifacts)
    scope = {'since': '2026-05-30T00:00:00Z', 'until': '2026-06-02T00:00:00Z'}
    frozen = reads.read('steps.list', scope)
    committed, release = threading.Event(), threading.Event()

    def fault(phase, messages):
        if phase == 'after_raw_commit' and any(kind == 'begin' for kind, *_ in messages):
            committed.set()
            assert release.wait(10), 'Test did not release its own writer'

    raw.fault_hook = fault
    workers = ReplayWorkers(raw, derived, lambda: None)
    async def cycle():
        await workers._cycle(asyncio.get_running_loop())

    def write_complete_record():
        # Hold only the test's recorder queue while enqueueing this tiny record.
        # flush releases the RLock, so every event reaches one real raw commit.
        with raw._condition:
            return record(system, session='last', stamp=1780185500000100)

    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            workers.executor = pool
            pending = pool.submit(write_complete_record)
            assert committed.wait(5)
            watermark = raw.get_watermarks()[0]
            hidden_context = {'catalog_revision': raw.catalog.revision, 'commit_seq': [watermark]}
            day = DayRef(watermark['source_id'], watermark['day'])
            root_before = derived.get_generation(day)
            asyncio.run(cycle())
            # A normal writer gap is pending work, not a completed watermark or
            # failed parser. Publishing it would permanently skip the last row.
            deferred = workers.completed.get((watermark['source_id'], watermark['day'])) != watermark['commit_seq']
            unchanged = derived.get_generation(day) == root_before
            failures = workers.health['failed_count']
            release.set()
            last = pending.result(timeout=5)
            assert raw.get_watermarks()[0] == watermark, 'Confirmation must add no new raw facts'
            with FactReadSession(raw) as facts:
                # Confirmation can finish after context capture but before the
                # guard inspects receipts. Its newer revision is still hidden.
                assert not facts.replay_catalog_ready(hidden_context)
            asyncio.run(cycle())
        current = reads.read('steps.list', scope)
        rows = current['data']['items']
        assert len(rows) == existing_count + 1
        assert all(row['parse_state'] == 'complete' and row['membership'] == 'computed' for row in rows)
        assert any(row['step_id'] == last.step_id for row in rows)
        assert deferred and unchanged and failures == 0
        assert workers.health['failed_count'] == 0
        assert reads.read('steps.list', {'snapshot_id': frozen['snapshot_id']})['data'] == frozen['data']
    finally:
        release.set()
        raw.fault_hook = None


def test_older_vector_ignores_uncommitted_and_future_receipts(system):
    from uuid import uuid4
    from ccwa.core.ids import ExchangeKey
    raw = system[0]
    first = record(system)
    context = {'catalog_revision': raw.catalog.revision, 'commit_seq': raw.get_watermarks()}
    raw.catalog.reserve(ExchangeKey(raw.source_id, uuid4()), first.day)
    record(system, session='newer', stamp=1780185500000100)
    with FactReadSession(raw) as facts:
        assert facts.replay_catalog_ready(context)


def test_incremental_batches_reject_receipts_outside_the_frozen_catalog(system):
    raw = system[0]
    first = record(system)
    day = DayRef(raw.source_id, first.day)
    before = raw.get_watermarks([day])[0]['commit_seq']
    revision = raw.catalog.revision
    last = record(system, session='later', stamp=1780185500000100)
    hidden = {'catalog_revision': revision, 'resolved_days': [day.to_dict()],
              'commit_seq': raw.get_watermarks([day])}
    with FactReadSession(raw) as facts:
        assert not facts.replay_catalog_ready(hidden)
        assert [row['step_id'] for batch in facts.replay_batches(hidden, day, None)
                for row in batch] == [first.step_id]
        with pytest.raises(AppError) as caught:
            list(facts.replay_batches(hidden, day, before))
        assert caught.value.code == 'revision_conflict'
        assert caught.value.details['reason'] == 'unconfirmed_exchange'
        visible = hidden | {'catalog_revision': raw.catalog.revision}
        assert facts.replay_catalog_ready(visible)
        assert [row['step_id'] for batch in facts.replay_batches(visible, day, before)
                for row in batch] == [last.step_id]


def test_same_commit_waits_for_every_receipt_confirmation(system, monkeypatch):
    import json
    raw, artifacts, derived, *_ = system
    blocked, release = threading.Event(), threading.Event()
    committed_batches, confirmed = [], []
    original_confirm = raw.catalog.confirm

    def confirm(key):
        if confirmed:
            blocked.set()
            assert release.wait(10), 'Test did not release the second confirmation'
        result = original_confirm(key)
        confirmed.append(str(key.exchange_id))
        return result

    def fault(phase, messages):
        if phase == 'after_raw_commit':
            committed_batches.append([str(handle.key.exchange_id) for kind, handle, _ in messages if kind == 'begin'])

    monkeypatch.setattr(raw.catalog, 'confirm', confirm)
    raw.fault_hook = fault
    handles = []
    workers = ReplayWorkers(raw, derived, lambda: None)
    reads = ReadService(raw, derived, artifacts)
    async def cycle():
        await workers._cycle(asyncio.get_running_loop())
    try:
        # Enqueue both complete records before the writer acquires this queue.
        # Their real commit is checked below, rather than relying on a sleep.
        with raw._condition:
            for number in range(2):
                handle = raw.begin({'line_id': 'line', 'method': 'POST', 'path': '/v1/messages',
                    'upstream_safe': 'https://synthetic.invalid', 'headers': [
                        ('content-type', 'application/json'), ('user-agent', 'claude-cli/2.1.280'),
                        ('x-claude-code-session-id', 'same-commit')]})
                handles.append(handle)
                raw.offer(handle, 'request', json.dumps({'model': 'synthetic', 'max_tokens': 20,
                    'messages': [{'role': 'user', 'content': f'fixture {number}'}]}).encode())
                raw.event(handle, 'request_body_end')
                raw.event(handle, 'response_headers', {'status_code': 200}, headers=(('content-type', 'application/json'),))
                raw.offer(handle, 'response', json.dumps({'id': f'r-{number}', 'type': 'message',
                    'role': 'assistant', 'model': 'synthetic', 'stop_reason': 'end_turn',
                    'content': [{'type': 'text', 'text': 'done'}]}).encode())
                raw.finish(handle, status_code=200)
        assert blocked.wait(5)
        identities = [str(handle.key.exchange_id) for handle in handles]
        assert committed_batches == [identities] and confirmed == identities[:1]
        watermark = raw.get_watermarks()[0]
        day = DayRef(watermark['source_id'], watermark['day'])
        frozen = reads.read('steps.list', {})
        assert [row['step_id'] for row in frozen['data']['items']] == [handles[0].step_id]
        with ThreadPoolExecutor(max_workers=2) as pool:
            workers.executor = pool
            asyncio.run(cycle())
            assert derived.get_generation(day) is None
            assert workers.completed.get((watermark['source_id'], watermark['day'])) != watermark['commit_seq']
            assert workers.health['pending_days'] == 1 and workers.health['failed_count'] == 0
            release.set()
            assert raw.flush()
            assert confirmed == identities and committed_batches == [identities]
            assert raw.get_watermarks()[0] == watermark
            asyncio.run(cycle())
        current = reads.read('steps.list', {})['data']['items']
        assert {row['step_id'] for row in current} == {handle.step_id for handle in handles}
        assert all(row['parse_state'] == 'complete' and row['membership'] == 'computed' for row in current)
        assert workers.health['failed_count'] == 0
        assert reads.read('steps.list', {'snapshot_id': frozen['snapshot_id']})['data'] == frozen['data']
    finally:
        release.set()
        raw.fault_hook = None


def test_confirmed_streaming_partial_is_published_before_exchange_finishes(system):
    import json
    raw, artifacts, derived, *_ = system
    handle = raw.begin({'line_id': 'line', 'method': 'POST', 'path': '/v1/messages',
        'upstream_safe': 'https://synthetic.invalid', 'headers': [('content-type', 'application/json')]})
    raw.offer(handle, 'request', json.dumps({'model': 'synthetic', 'max_tokens': 20,
        'messages': [{'role': 'user', 'content': 'streaming fixture'}]}).encode())
    raw.event(handle, 'request_body_end')
    assert raw.flush()
    workers = ReplayWorkers(raw, derived, lambda: None)
    async def cycle():
        await workers._cycle(asyncio.get_running_loop())
    with ThreadPoolExecutor(max_workers=2) as pool:
        workers.executor = pool
        asyncio.run(cycle())
    value = ReadService(raw, derived, artifacts).read('steps.list', {})['data']['items'][0]
    assert value['step_id'] == handle.step_id and value['capture_state'] == 'recording'
    assert value['parse_state'] != 'pending' and value['membership'] == 'computed'
    assert workers.health['failed_count'] == 0
    raw.finish(handle, status_code=200)
    assert raw.flush()


@pytest.mark.parametrize('timeline', [False, True], ids=['protocol-only', 'full-timeline'])
def test_incomplete_legacy_publication_rebuilds_without_new_raw_facts(system, monkeypatch, timeline):
    from ccwa.query import timeline_workers, workers as worker_module
    from ccwa.timeline import kinds, types
    raw, artifacts, derived, *_ = system
    committed, release = threading.Event(), threading.Event()
    scope = {'since': '2026-05-30T00:00:00Z', 'until': '2026-06-02T00:00:00Z'}
    reads = ReadService(raw, derived, artifacts)
    def fault(phase, messages):
        if phase == 'after_raw_commit' and any(kind == 'begin' for kind, *_ in messages):
            committed.set()
            assert release.wait(10)
    def write():
        with raw._condition:
            return record(system, session='last', stamp=1780185500000100)
    def cycle(workers):
        async def once():
            await workers._cycle(asyncio.get_running_loop())
        asyncio.run(once())
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            with monkeypatch.context() as legacy:
                for module in (types, kinds, timeline_workers, worker_module):
                    legacy.setattr(module, 'RULE_VERSION', '2026-11-04.2')
                legacy.setattr(worker_module, 'VERSIONS', {key: value for key, value in worker_module.VERSIONS.items() if key != 'replay'})
                legacy.setattr(FactReadSession, 'replay_catalog_ready', lambda self, context: True)
                # Legacy replay scanned only the visible catalog. Today's delta
                # reader independently rejects unconfirmed receipt locations.
                batches = FactReadSession.replay_batches
                legacy.setattr(FactReadSession, 'replay_batches',
                    lambda self, context, day, after: batches(self, context, day, None))
                record(system)
                old_workers = ReplayWorkers(raw, derived, lambda: None)
                old_workers.executor = pool
                if timeline:
                    publish(system)
                else:
                    derived.publish_roots([old_workers.replay_day(raw.get_watermarks()[0])])
                    legacy.setattr(old_workers, 'publish_available', derived.publish_roots)
                raw.fault_hook = fault
                pending = pool.submit(write)
                assert committed.wait(5)
                cycle(old_workers)
                mark = raw.get_watermarks()[0]
                assert old_workers.health['failed_count'] == 0
                assert old_workers.completed[mark['source_id'], mark['day']] == mark['commit_seq']
                release.set()
                last = pending.result(timeout=5)
                cycle(old_workers)
                assert raw.get_watermarks() == [mark]
                assert old_workers.health['failed_count'] == 0
                frozen = reads.read('steps.list', scope)
                assert next(row for row in frozen['data']['items'] if row['step_id'] == last.step_id)['parse_state'] == 'pending'
            watermarks = raw.get_watermarks()
            day = DayRef(watermarks[0]['source_id'], watermarks[0]['day'])
            old_root = derived.get_generation(day)
            old_versions = derived.generation_info(day, old_root)['versions']
            assert 'replay' not in old_versions
            assert old_versions.get('timeline') == ('2026-11-04.2' if timeline else None)
            workers = ReplayWorkers(raw, derived, lambda: None)
            workers.executor = pool
            cycle(workers)
        assert raw.get_watermarks() == watermarks
        assert derived.get_generation(day) != old_root
        assert derived.generation_info(day, derived.get_generation(day))['versions']['replay'] == worker_module.VERSIONS['replay']
        current = reads.read('steps.list', scope)['data']['items']
        assert len(current) == 2 and all(row['parse_state'] == 'complete' and row['membership'] == 'computed' for row in current)
        assert reads.read('steps.list', {'snapshot_id': frozen['snapshot_id']})['data'] == frozen['data']
        assert workers.health['failed_count'] == 0
    finally:
        release.set()
        raw.fault_hook = None


def test_go_dialect_upgrade_corrects_timing_without_rewriting_frozen_rows(system, monkeypatch):
    from dataclasses import replace
    import time
    from ccwa.protocol import service as protocol
    from ccwa.query import workers as replay
    from test_timeline_store import read

    raw, _, derived, *_ = system
    start = time.monotonic_ns() - 100_000_000
    handle = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/chat/completions",
        "upstream_safe": "https://opencode.ai/zen/go/v1", "started_mono_ns": start,
        "headers": (("content-type", "application/json"),)})
    request = b'{"model":"fixture","stream":true,"messages":[{"role":"user","content":"test"}]}'
    assert raw.offer(handle, "request", request, start + 1_000_000)
    assert raw.event(handle, "request_body_end", mono_ns=start + 2_000_000)
    sent = start + 3_000_000
    assert raw.event(handle, "upstream_send_end", mono_ns=sent)
    assert raw.event(handle, "response_headers", {"status_code": 200}, mono_ns=sent + 4_000_000,
                     headers=(("content-type", "text/event-stream"),))
    for ms, frame in [
        (7, b'data: {"choices":[{"index":0,"delta":{"reasoning":"one"}}]}\n\n'),
        (11, b'data: {"choices":[{"index":0,"delta":{"reasoning":"two"}}]}\n\n'),
        (19, b'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'),
    ]:
        assert raw.offer(handle, "response", frame, sent + ms * 1_000_000)
    raw.finish(handle, status_code=200)
    assert raw.flush()
    marks = raw.get_watermarks()
    params = {"fields": "timing"}

    # The earlier Go profile recognized only the long field. No raw commit,
    # parser version, or timeline rule changes between the two publications.
    with monkeypatch.context() as legacy:
        resolve = protocol.resolve
        legacy.setattr(protocol, "resolve", lambda s: replace(resolve(s), reasoning_fields=("reasoning_content",)))
        legacy.setattr(protocol, "DIALECT_VERSION", "2026-12-18.1")
        legacy.setattr(replay, "VERSIONS", replay.VERSIONS | {"dialect": protocol.DIALECT_VERSION})
        publish(system)
        old = read(system, "steps.list", params)
        assert old["data"]["rows"][0][3:6] == [19, None, 0]

    workers = ReplayWorkers(raw, derived, lambda: None)

    async def cycle():
        await workers._cycle(asyncio.get_running_loop())

    with ThreadPoolExecutor(max_workers=2) as pool:
        workers.executor = pool
        asyncio.run(cycle())
    assert workers.health["failed_count"] == 0
    assert raw.get_watermarks() == marks
    row, = read(system, "steps.list", params)["data"]["rows"]
    assert row[0] == handle.step_id
    assert row[3:6] == [7, 4, 0]
    retained = read(system, "steps.list", params | {"snapshot_id": old["snapshot_id"]})
    assert retained["data"] == old["data"]
