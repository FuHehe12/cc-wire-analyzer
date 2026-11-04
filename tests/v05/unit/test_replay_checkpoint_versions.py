# feature_ids: REC-04, REC-06, PRO-01, NFR-04
"""261104_末条录制派生发布漏调度: an upgrade must reject stale private roots."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
import threading
from uuid import uuid4

import pytest

from ccwa.core.ids import DayRef
from ccwa.query.cursors import canonical
from ccwa.query.jobs import JobManager
from ccwa.query.reads import ReadService
from ccwa.query import workers as worker_module
from ccwa.query.workers import ReplayWorkers
from ccwa.store.read_session import FactReadSession
from test_timeline_store import system, record, publish


@pytest.mark.parametrize('timeline', [False, True], ids=['protocol-only', 'full-timeline'])
def test_resume_upgrades_stale_private_checkpoint_at_original_watermark(system, monkeypatch, timeline):
    raw, artifacts, derived, *_ = system
    record(system)
    publish(system)
    reads = ReadService(raw, derived, artifacts)
    scope = {'since': '2026-05-30T00:00:00Z', 'until': '2026-06-02T00:00:00Z'}
    frozen = reads.read('steps.list', scope)
    committed, release = threading.Event(), threading.Event()
    def fault(phase, messages):
        if phase == 'after_raw_commit' and any(kind == 'begin' for kind, *_ in messages):
            committed.set()
            assert release.wait(10)
    def write():
        with raw._condition:
            return record(system, session='last', stamp=1780185500000100)
    raw.fault_hook = fault
    jobs = None
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(write)
            assert committed.wait(5)
            watermark = raw.get_watermarks()[0]
            day = DayRef(watermark['source_id'], watermark['day'])
            legacy_versions = {key: value for key, value in worker_module.VERSIONS.items() if key != 'replay'}
            with monkeypatch.context() as legacy:
                legacy.setattr(worker_module, 'VERSIONS', legacy_versions)
                legacy.setattr(FactReadSession, 'replay_catalog_ready', lambda self, context: True)
                private = ReplayWorkers(raw, derived, lambda: None).replay_day(watermark, force=True)
            assert len(derived.list_entities(day, 'protocol', private['generation_ref'])) == 1
            release.set()
            last = pending.result(timeout=5)
        assert raw.get_watermarks() == [watermark]
        args = {'days': [day.to_dict()], 'timeline': timeline}
        reservation = artifacts.idem_begin('shared', 'cache.rebuild', str(uuid4()), args)
        old_job = artifacts.create_job(reservation, phase='process', args_safe=args, object_ref={'type': 'cache'}, unit='items')
        frozen_hash = hashlib.sha256(canonical([day.to_dict()])).hexdigest()
        old_hash = hashlib.sha256(canonical(watermark | {'versions': legacy_versions})).hexdigest()
        artifacts.put_job_part(old_job['job_id'], 0, frozen_hash, state='succeeded', result_ref={'watermarks': [watermark]})
        artifacts.put_job_part(old_job['job_id'], 1, old_hash, state='succeeded', result_ref={'root': private})
        # Repository restart converts this unfinished queued task to interrupted;
        # the real JobManager must automatically resume its persisted parts.
        artifacts.start()
        assert artifacts.get_job(old_job['job_id'])['state'] == 'interrupted'
        jobs = JobManager(artifacts)
        workers = ReplayWorkers(raw, derived, lambda: None, jobs=jobs, cache_days=lambda: 0)
        replayed = []
        replay = workers.replay_day
        def counted(item, **kwargs):
            replayed.append(dict(item))
            return replay(item, **kwargs)
        monkeypatch.setattr(workers, 'replay_day', counted)
        jobs.start()
        assert jobs.wait_idle(15)
        finished = jobs.get(old_job['job_id'])
        assert finished['state'] == 'succeeded', finished
        current = reads.read('steps.list', scope)['data']['items']
        assert len(current) == 2 and all(row['parse_state'] == 'complete' for row in current)
        assert any(row['step_id'] == last.step_id for row in current)
        if timeline:
            assert all(row['membership'] == 'computed' for row in current)
        assert replayed == [watermark]
        assert raw.get_watermarks() == [watermark]
        assert reads.read('steps.list', {'snapshot_id': frozen['snapshot_id']})['data'] == frozen['data']
        active = derived.generation_info(day, derived.get_generation(day))['versions']
        assert {key: value for key, value in active.items() if key != 'timeline'} == worker_module.VERSIONS
        saved = artifacts.get_job_part(old_job['job_id'], 1)
        assert saved['input_hash'] == old_hash  # Original task input identity is immutable.
        assert json.loads(saved['result_ref_json'])['root']['generation_ref'] != private['generation_ref']
    finally:
        release.set()
        raw.fault_hook = None
        if jobs:
            jobs.close()
