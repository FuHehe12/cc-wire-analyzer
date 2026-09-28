"""Q-10 regressions: bounded groups and evidenced parent-call projection."""
import json
from ccwa.query.timeline_projection import graph_page
from ccwa.store.timeline_spool import TimelineSpool
from ccwa.timeline.codec import encode, decode
from ccwa.timeline.content import reader_for
from ccwa.timeline.indexed import rebuild, projection
from test_timeline import make_step
from test_timeline_tools_timing import tool_response, tool_history
from test_timeline_store import system, record, publish, read


def test_graph_page_does_not_repeat_all_300_group_members():
    items = [{"step_id":f"st_{n:050d}", "lane":{"lane_id":"lane", "session_id":"session"},
        "node":{"status":"ok"}, "membership":{"confidence":"reported"}, "edges":[],
        "groups":[{"group_id":"turn", "type":"turn"}]} for n in range(300)]
    result = graph_page(items, items[:2], total=300)
    assert result["groups"][0]["step_ids"] == [i["step_id"] for i in items[:2]]
    assert result["groups"][0]["summary"]["step_count"] == 300
    assert len(json.dumps(result).encode()) < 4096


def test_parent_call_projection_includes_its_reported_trigger(tmp_path):
    response = tool_response()
    response["content"][0]["name"] = "subagent"
    parent = make_step(1, client="opencode", version="2.0.15", headers=(("x-opencode-session","parent"),), response=response)
    child = make_step(2, client="opencode", version="2.0.15", headers=(("x-opencode-session","child"),("x-parent-session-id","parent")))
    history = tool_history(json.dumps({"sessionID":"child", "status":"completed"}))
    history[1]["content"][0]["name"] = "subagent"
    result = make_step(3, client="opencode", version="2.0.15", headers=(("x-opencode-session","parent"),), messages=history)
    steps = [parent, child, result]
    with TimelineSpool(tmp_path, encode, decode) as work:
        for step in steps: work.add_step(step)
        rebuild(work, reader_for(steps))
        row = projection(work, parent)
    triggers = [e for e in row["edges"] if e["type"] == "trigger"]
    assert len(triggers) == 1
    assert triggers[0]["from_ref"]["id"] == row["calls"][0]["tool_call_id"]
    assert triggers[0]["to_ref"]["type"] == "session"
    assert triggers[0]["evidence"]


def test_relation_projection_reports_unresolved_and_omits_ordinary_graph(system):
    record(system)
    record(system, actor="child", request={"model":"synthetic", "max_tokens":20,
        "system":"x-anthropic-billing-header: cc_version=2.1.280; cc_is_subagent=true;",
        "messages":[{"role":"user","content":"task"}]})
    publish(system)
    sid = read(system)["data"]["items"][0]["session_id"]
    page = read(system,"sessions.timeline",{"fields":"relations","max_bytes":16384},{"id":sid})
    data = page["data"]
    assert data["fields"] == "relations" and "nodes" not in data
    assert data["recorded_only"] is True
    assert any(i["kind"] == "unresolved" and i["reason"] == "trigger_not_recorded" for i in data["items"])
    assert page["coverage"]["complete"] and not page["next"]["page"]
    assert len(json.dumps(page).encode()) < 16384
