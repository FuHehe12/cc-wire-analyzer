"""Real SQLite work growth, including old files without commit lookup indexes."""
from uuid import uuid4

from ccwa.core.ids import ExchangeKey
from ccwa.store.legacy_write import append
from ccwa.store.raw import RawDay
from ccwa.store.schema import FACT_TABLES


def test_readonly_legacy_fact_verification_scales_with_history(tmp_path):
    measurements = []
    source = str(uuid4())
    record = {"ts_start":"2026-06-01T00:00:00Z", "request":{"body":{"messages":[
        {"role":"user","content":"synthetic repeated history 中文 "*200}]}},
        "response":{"status":200,"content_blocks":[{"type":"text","text":"synthetic answer"}]}}
    for count in (30,90):
        path = tmp_path/f"history-{count}.sqlite"
        day = RawDay(path,source_id=source,day="2026-06-01",source_kind="legacy")
        try:
            for number in range(count):
                append(day,ExchangeKey(source,uuid4()),number+1,record,number+1,"ab"*32,number,"UTC")
            # Emulate an existing schema-1 database, without additive indexes.
            for table in FACT_TABLES:
                for row in list(day.connection.execute(f"PRAGMA index_list({table})")):
                    name = row[1]
                    columns = [item[2] for item in day.connection.execute(f"PRAGMA index_info({name})")]
                    if columns == ["commit_seq"]:
                        day.connection.execute(f'DROP INDEX "{name}"')
        finally:
            day.close()
        before = path.read_bytes()
        reader = RawDay(path,source_id=source,day="2026-06-01",readonly=True)
        progress = [0]
        def instruction_batch():
            progress[0] += 1
            return 0
        try:
            reader.connection.set_progress_handler(instruction_batch,100)
            assert reader.verify()["commit_seq"] == count
        finally:
            reader.connection.set_progress_handler(None,0)
            reader.close()
        assert path.read_bytes() == before
        measurements.append(progress[0])
    # Tripling a file can add sorting overhead, but must not repeat a full
    # history scan per commit. SQLite VM work is deterministic, unlike time.
    assert measurements[1] < measurements[0]*4.5, measurements
