"""Readers may freeze immediately after the first receipt reservation."""
import threading
from ccwa.store import CaptureStore
from ccwa.store.artifacts import ArtifactStore
from ccwa.store.derived import DerivedStore
from ccwa.query.reads import ReadService


def test_reserved_first_day_is_readable_before_first_exchange_commit(tmp_path):
    reserved, release = threading.Event(), threading.Event()
    def fault(phase, value):
        if phase == "after_reserve":
            reserved.set()
            assert release.wait(5)
    raw = CaptureStore(tmp_path,fault_hook=fault).start()
    artifacts = ArtifactStore(tmp_path).start()
    derived = DerivedStore(raw.catalog,artifacts).start()
    reads = ReadService(raw,derived,artifacts)
    try:
        handle=raw.begin({"line_id":"line","method":"POST","path":"/v1/messages",
            "upstream_safe":"https://synthetic.invalid","headers":[]})
        raw.finish(handle,status_code=200)
        assert reserved.wait(5)
        frozen=reads.read("steps.list",{})
        assert frozen["data"]["items"] == [] and frozen["coverage"]["complete"]
        release.set()
        assert raw.flush()
        current=reads.read("steps.list",{})
        assert [item["step_id"] for item in current["data"]["items"]] == [handle.step_id]
        again=reads.read("steps.list",{"snapshot_id":frozen["snapshot_id"]})
        assert again["data"]["items"] == []
    finally:
        release.set()
        raw.close()
        artifacts.close()



def test_new_catalog_receipts_do_not_leak_past_an_older_raw_watermark(tmp_path):
    from ccwa.store.read_session import FactReadSession
    raw=CaptureStore(tmp_path).start()
    def save():
        handle=raw.begin({"line_id":"line","method":"POST","path":"/v1/messages",
            "upstream_safe":"https://synthetic.invalid","headers":[]})
        raw.finish(handle,status_code=200)
        assert raw.flush()
        return handle
    try:
        first=save()
        watermarks=raw.get_watermarks()
        for _ in range(4):save()
        context={"catalog_revision":raw.catalog.revision, "commit_seq":watermarks,
            "resolved_days":[{k:w[k] for k in ("source_id","day")} for w in watermarks]}
        with FactReadSession(raw) as facts:
            records=facts.list_records_at(context,limit=1)
        assert [row["step_id"] for row in records] == [first.step_id]
        assert [r["step_id"] for r in raw.list_records_at(context,limit=1)] == [first.step_id]
        assert raw.list_records_at(context,limit=1,before_ingest_seq=records[0]["ingest_seq"]) == []
    finally:
        raw.close()
