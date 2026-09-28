"""Disposable result pages preserve transaction, expiration and character offsets."""
from types import SimpleNamespace
import sqlite3
import pytest

from ccwa.core.errors import AppError
from ccwa.store.analysis_cache import AnalysisCache


def test_result_pages_text_windows_and_transaction_rollback(tmp_path):
    clock = [100]
    cache = AnalysisCache(SimpleNamespace(path=tmp_path/"artifacts.sqlite", clock_us=lambda: clock[0])).start()
    run = cache.create({"snapshot_id": "frozen"}, {"before": None}, 200)
    with cache.batch(run) as batch:
        for number in range(9):
            batch.put("hits", f"{number:03}", {"value": number})
        batch.text("a", 0, "ab😀")
        batch.text("a", 3, "汉字end")
        batch.save({"before": 4})
    assert cache.texts(run, "a", offset=2, length=4) == "😀汉字e"
    assert list(cache.text_chunks(run, "a")) == ["ab😀", "汉字end"]
    assert [item["data"]["value"] for item in cache.rows(run, "hits", after="002", limit=2)] == [3, 4]
    with pytest.raises(RuntimeError):
        with cache.batch(run) as batch:
            batch.put("hits", "009", {"value": 9})
            batch.save({"before": 3}, done=True)
            raise RuntimeError("synthetic abort")
    assert cache.count(run, "hits") == 9
    assert cache.get(run)["state"] == {"before": 4}
    assert not cache.get(run)["done"]
    with cache.batch(run) as batch:
        assert batch.unique("seen", "one", {})
        assert not batch.unique("seen", "one", {})
    clock[0] = 200
    with pytest.raises(AppError) as error:
        cache.get(run)
    assert error.value.code == "cursor_expired"
    cache.cleanup()
    assert cache.count(run, "hits") == 0


def test_v1_disposable_cache_upgrade_never_changes_user_artifacts(tmp_path):
    artifacts = tmp_path/"artifacts.sqlite"
    artifacts.write_bytes(b"synthetic-user-state-sentinel")
    owner = SimpleNamespace(path=artifacts, clock_us=lambda: 100)
    cache = AnalysisCache(owner).start()
    with sqlite3.connect(cache.path) as connection:
        connection.execute("UPDATE analysis_meta SET version=1")
        connection.execute("INSERT INTO analysis_runs VALUES('legacy','{}','{}',200,1)")
        connection.execute("INSERT INTO analysis_rows VALUES('legacy','items','0','{}')")
    fresh = AnalysisCache(owner).start()
    with sqlite3.connect(cache.path) as connection:
        assert connection.execute("SELECT version FROM analysis_meta").fetchone()[0] == 2
        assert connection.execute("SELECT count(*) FROM analysis_rows").fetchone()[0] == 0
    run = fresh.create({}, {}, 200)
    assert fresh.get(run)["id"] == run
    assert artifacts.read_bytes() == b"synthetic-user-state-sentinel"
