"""Small Q-06 content must not grow with repeated cumulative history."""
import json
import sqlite3

import pytest
from ccwa.core.errors import AppError
from ccwa.query.cursors import canonical
from test_timeline_store import system, record, publish, read


def repeated_call(system):
    answer = {"id":"r", "type":"message", "role":"assistant", "model":"synthetic",
        "content":[{"type":"tool_use","id":"c","name":"Read","input":{"file_path":"one.txt"}}],
        "stop_reason":"tool_use", "usage":{"input_tokens":1,"output_tokens":1}}
    record(system,response=answer)
    history = {"model":"synthetic","max_tokens":20,"messages":[{"role":"user","content":"hello"},
        {"role":"assistant","content":answer["content"]},
        {"role":"user","content":[{"type":"tool_result","tool_use_id":"c","content":"unique answer"}]}]}
    for n in range(35):record(system,stamp=1780185600000000+n,request=history)
    history["messages"][-1]["content"][0]["content"] = "changed answer"
    record(system,stamp=1780185600000100,request=history)
    publish(system)
    # Discovery is separate from the Q-06 single-result read.
    calls=read(system,"tools.list",{"client_session_id":"s","max_bytes":8192})
    return calls["data"]["items"][0]


def test_repeated_tool_result_detail_fits_small_budget_and_full_occurrences_continue(system):
    call = repeated_call(system)
    detail=read(system,"tools.get",{"max_bytes":8192},{"id":call["tool_call_id"]})
    assert json.loads(detail["data"]["input"]["text"]) == {"file_path":"one.txt"}
    assert len(detail["data"]["results"]) == 2
    assert {r["content"]["text"] for r in detail["data"]["results"]} == {"unique answer", "changed answer"}
    assert detail["data"]["call"]["visible_result_count"] == 36
    assert detail["data"]["call"]["result_occurrences_complete"] is False
    assert not detail["next"]["page"] and not detail["next"]["parts"]
    assert len(json.dumps(detail).encode()) < 8192
    all_results=read(system,"tools.get",{"max_bytes":8192,"occurrences":"all","limit":1},{"id":call["tool_call_id"]})
    assert len(all_results["data"]["results"]) == 1 and all_results["next"]["page"]


def test_full_history_reuses_readers_even_when_a_page_needs_multiple_projections(system, monkeypatch):
    cid = repeated_call(system)["tool_call_id"]
    service = system[3]
    args = {"_context": {"path": {"id": cid}}, "max_bytes": 8192, "occurrences": "all", "view": "full"}
    context, scope, page, options, path, _ = service.context("tools.get", args)
    entries, stats = service.collect(context, scope, options, operation="tools.get")
    items, project = service.prepare("tools.get", context, scope, options, path, entries, stats)
    assert len(items) == 36

    opened = []
    original = sqlite3.connect
    def counted(path, *a, **kw):
        db = original(path, *a, **kw)
        opened.append((str(path), db))
        return db
    monkeypatch.setattr(sqlite3, "connect", counted)
    def render():
        return service.page("tools.get", context, scope, page, options, path, 0, items, project, stats)

    value = render()
    data = value["data"]
    assert len(canonical(value)) <= 8192 and value["next"]["page"]
    assert data["call"]["visible_result_count"] == 36 and data["input"]["is_last"]
    assert [r["occurrence_id"] for r in data["results"]] == [r["occurrence_id"] for r in items[:len(data["results"])]]
    assert len(data["results"]) > 1
    assert len(data["results"]) == 3 and not value["next"]["parts"]
    assert json.loads(data["input"]["text"]) == {"file_path": "one.txt"}
    assert [r["content"]["text"] for r in data["results"]] == ["unique answer"] * 3
    # One catalog plus one derived database for each side of midnight.
    assert len(opened) == len({path for path, db in opened}) == 3
    assert all("mode=ro" in path for path, db in opened)
    for _, db in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")

    opened.clear()
    read_content = service.derived.read_content
    def fail_on_result(day, ref, *a):
        if ref == items[0]["content_ref"]["read_ref"]:
            raise AppError("integrity_failed")
        return read_content(day, ref, *a)
    monkeypatch.setattr(service.derived, "read_content", fail_on_result)
    with pytest.raises(AppError) as exc:
        render()
    assert exc.value.code == "integrity_failed" and opened
    for _, db in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")
