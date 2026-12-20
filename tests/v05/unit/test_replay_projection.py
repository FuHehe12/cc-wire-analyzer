# feature_ids: PRO-02, TOOL-07, REC-04
"""Bounded hot-path shortcuts retain every occurrence and the same wire values."""
from contextlib import contextmanager
from types import MappingProxyType
from uuid import uuid4

import pytest

from ccwa.core.ids import DayRef, ExchangeKey
from ccwa.core.schema import json_value
from ccwa.protocol.types import to_dict
from ccwa.store import search
from test_timeline_store import system, record, publish


def test_filter_projection_keeps_each_tool_name_once_without_changing_occurrences():
    from ccwa.store.entity_codec import protocol_summary

    names = ["Read", "Edit", "Read", None, "read", None, {"bad": 1}]
    parts = [{"kind": "tool_call", "payload": {"name": name}} for name in names]
    parts.extend([{"kind": "media"}, {"kind": "media"}])
    original = {"request": {}, "response": {}, "parts": parts}
    summary = protocol_summary({"normalized": original})
    assert [item["payload"]["name"] for item in summary["parts"]] == ["Read", "Edit", None, "read", {"bad": 1}]
    assert summary["_search_excluded"] == {"media": 2}
    assert [item["payload"]["name"] for item in original["parts"][:-2]] == names


def test_repeated_content_probes_once_per_batch_keeps_all_search_occurrences(system, monkeypatch):
    open_db = search.opened
    probes = []

    @contextmanager
    def traced(*args, **kwargs):
        with open_db(*args, **kwargs) as db:
            db.set_trace_callback(lambda sql: probes.append(sql) if
                sql.startswith("SELECT document_id FROM search_documents") else None)
            yield db

    monkeypatch.setattr(search, "opened", traced)
    raw, _, store, _, _ = system
    handles = [record(system, stamp=1780185500000000+i) for i in range(5)]
    day = DayRef(raw.source_id, handles[0].day)
    publish(system)
    root = store.get_generation(day)
    idx = search.SearchIndex(store)
    assert all(len(list(idx.candidates(day, root, ["hello"], step_id=h.step_id))) == 1 for h in handles)
    with open_db(store._path(day), readonly=True) as db:
        distinct = db.execute("SELECT count(DISTINCT content_hash) FROM search_documents").fetchone()[0]
        assert 1 < distinct < db.execute("SELECT count(*) FROM search_occurrences").fetchone()[0]
    assert len(probes) == distinct


def test_search_without_step_summary_preserves_results_and_does_not_migrate_on_read(system):
    raw, _, store = system[:3]
    handle = record(system)
    publish(system)
    day = DayRef(raw.source_id, handle.day)
    root = store.get_generation(day)
    with search.opened(store._path(day)) as db:
        assert db.execute("SELECT COUNT(*) FROM search_steps WHERE step_id=?", (handle.step_id,)).fetchone()[0]
        db.execute("DROP TABLE search_steps")
    idx = search.SearchIndex(store)
    assert idx.indexed_parts(day, root, step_id=handle.step_id, zones=["request.text"]) == 1
    assert len(list(idx.candidates(day, root, ["hello"], step_id=handle.step_id))) == 1
    with search.opened(store._path(day), readonly=True) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='search_steps'").fetchone()


@pytest.mark.parametrize("limit", ["MAX_STEP_DOCUMENTS", "MAX_CANDIDATE_CHUNKS"])
def test_search_over_summary_bounds_falls_back_to_original_positions(system, monkeypatch, limit):
    monkeypatch.setattr(search, limit, 0)
    raw, _, store = system[:3]
    handle = record(system)
    publish(system)
    day = DayRef(raw.source_id, handle.day)
    root = store.get_generation(day)
    idx = search.SearchIndex(store)
    assert idx.indexed_parts(day, root, step_id=handle.step_id, zones=["request.text"]) == 1
    hits = list(idx.candidates(day, root, ["hello"], step_id=handle.step_id))
    assert len(hits) == 1 and hits[0]["zone"] == "request.text"
    assert "".join(idx.chunks(day, root, hits[0]["read_ref"])) == "hello"


def test_nested_dto_and_mapping_projection_preserves_scalars_and_ownership():
    key = ExchangeKey(uuid4(), uuid4())
    leaf = {"中文": [True, 7, None, 1.25, "🚀"]}
    projected = to_dict((key, MappingProxyType(leaf)))
    assert projected == [{"source_id": str(key.source_id), "exchange_id": str(key.exchange_id)}, leaf]
    cloned = json_value(projected)
    leaf["中文"].clear()
    assert projected[1]["中文"] == [True, 7, None, 1.25, "🚀"]
    projected[1]["中文"].clear()
    assert cloned[1]["中文"] == [True, 7, None, 1.25, "🚀"]


@pytest.mark.parametrize("bad", [{1: "x"}, {"\ud800": 1}, [float("nan")], {"v": float("inf")}, object()])
def test_fast_projection_never_bypasses_json_validation(bad):
    with pytest.raises(TypeError):
        json_value({"outer": bad})
