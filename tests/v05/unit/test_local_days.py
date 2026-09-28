"""Review M-05: local calendar boundaries for recording and interface usage."""
from datetime import datetime, timezone, timedelta

from ccwa.store import CaptureStore, ExchangeStart
from ccwa.store.artifacts import ArtifactStore
from ccwa.store.usage import UsageStore


class Shanghai(datetime):
    @classmethod
    def fromtimestamp(cls, stamp, tz=None):
        return datetime.fromtimestamp(stamp, tz if tz is not None else timezone(timedelta(hours=8)))


def test_capture_local_midnight_keeps_request_on_its_start_day(tmp_path, monkeypatch):
    import ccwa.store.recorder as recorder
    monkeypatch.setattr(recorder, 'datetime', Shanghai)
    before = int(datetime(2026,9,27,15,59,59,tzinfo=timezone.utc).timestamp()*1_000_000)
    store = CaptureStore(tmp_path,capture_timezone='local').start()
    try:
        a = store.begin(ExchangeStart('line','POST','/','https://synthetic.invalid',started_utc_us=before))
        b = store.begin(ExchangeStart('line','POST','/','https://synthetic.invalid',started_utc_us=before+2_000_000))
        store.append(a,'response',b'after midnight');store.finish(a);store.finish(b);assert store.flush()
        assert (a.day,b.day) == ('2026-09-27','2026-09-28')
        assert store.read_raw(a.step_id,'response').bytes == b'after midnight'
    finally:store.close()


def test_usage_uses_the_same_local_calendar_for_retention(tmp_path, monkeypatch):
    import ccwa.store.usage as usage_module
    monkeypatch.setattr(usage_module,'datetime',Shanghai)
    stamp = int(datetime(2026,9,27,20,tzinfo=timezone.utc).timestamp()*1_000_000)
    artifacts = ArtifactStore(tmp_path,clock_us=lambda:stamp).start()
    usage = UsageStore(artifacts).start()
    try:
        usage.record(operation_id='steps.list',parameter_names=[],status=200,response_bytes=20,elapsed_ms=1,truncated=False,request_id='synthetic')
        usage.queue.join()
        assert usage.view()['recent'][0]['day'] == '2026-09-28'
    finally:usage.close();artifacts.close()


def test_retention_policy_accepts_production_local_capture_zone():
    from types import SimpleNamespace
    from ccwa.app.retention import RetentionPolicy
    raw = SimpleNamespace(capture_timezone='local', catalog=None)
    policy = RetentionPolicy(None, SimpleNamespace(raw=raw, bundles=SimpleNamespace(store=raw)))
    assert policy.today() == datetime.now().date()
