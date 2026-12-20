"""Q-10 regressions: bounded groups and evidenced parent-call projection."""
import json
from dataclasses import replace

from ccwa.query.timeline_projection import graph_page, subagent_relations, changes
from ccwa.store.timeline_spool import TimelineSpool
from ccwa.timeline.codec import encode, decode
from ccwa.timeline.content import reader_for
from ccwa.timeline.indexed import rebuild, projection
from test_timeline import make_step, cc_headers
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


def test_relation_projection_reports_unresolved_and_omits_ordinary_graph(system, monkeypatch):
    from ccwa.store import query_projection

    record(system)
    record(system, actor="child", request={"model":"synthetic", "max_tokens":20,
        "system":"x-anthropic-billing-header: cc_version=2.1.280; cc_is_subagent=true;",
        "messages":[{"role":"user","content":"task"}]})
    publish(system)
    sid = read(system)["data"]["items"][0]["session_id"]
    full = []
    original = system[2].read_entity
    def track(day, kind, identity, root):
        full.append((kind, identity))
        return original(day, kind, identity, root)
    monkeypatch.setattr(system[2], "read_entity", track)
    page = read(system,"sessions.timeline",{"fields":"relations","max_bytes":16384},{"id":sid})
    data = page["data"]
    assert data["fields"] == "relations" and "nodes" not in data
    assert data["recorded_only"] is True
    assert any(i["kind"] == "unresolved" and i["reason"] == "trigger_not_recorded" for i in data["items"])
    assert page["coverage"]["complete"] and not page["next"]["page"]
    assert len(json.dumps(page).encode()) < 16384
    assert not full

    # A summary without edge types cannot establish the absence of a trigger.
    summary = query_projection.timeline_summary
    monkeypatch.setattr(query_projection, "timeline_summary", lambda *args: {
        k: v for k, v in summary(*args).items() if k != "edge_types"})
    legacy = read(system, "sessions.timeline", {"fields": "relations"}, {"id": sid})
    assert legacy["data"] == data and legacy["coverage"] == page["coverage"]
    assert len(full) == 2 and all(kind == "timeline" for kind, _ in full)


def test_relation_projection_keeps_reported_parent_evidence(system):
    from test_thread_scopes import emit

    question = [{"role": "user", "content": "check"}]
    reply = {"id": "r", "type": "message", "role": "assistant", "model": "synthetic",
        "content": [{"type": "text", "text": "done"}], "stop_reason": "end_turn"}
    for actor, parent in (("main", None), ("worker", "main")):
        emit(system, actor, parent, None, "line", question, reply)
    publish(system)
    rows = read(system, params={"client_session_id": "scope-shared"})["data"]["items"]
    items = [item for row in rows for item in read(system, "sessions.timeline", {"fields": "relations"},
        {"id": row["session_id"]})["data"]["items"]]
    assert any(i["kind"] == "relation" and i["relation"]["type"] == "parent_executor"
               and i["relation"]["evidence"] for i in items)


def test_actorless_subagent_steps_do_not_borrow_or_merge_on_main_session_identity():
    entries = [{"timeline": {"step_id": f"step-{n}", "edges": [],
        "classification": {"kind": "subagent"},
        "membership": {"actor_id": None, "session_id": "shared-with-main"}}} for n in range(2)]
    rows = subagent_relations(entries)
    assert len(rows) == 1 and rows[0]["kind"] == "unresolved_requests"
    assert rows[0]["step_refs"] == [{"type": "step", "id": "step-0"}, {"type": "step", "id": "step-1"}]
    assert rows[0]["step_count"] == 2 and rows[0]["agent_count"] is None
    assert rows[0]["reason"] == "executor_identity_missing"


def test_reported_executor_still_groups_repeated_subagent_requests():
    entries = [{"timeline": {"step_id": f"step-{n}", "edges": [],
        "classification": {"kind": "subagent"},
        "membership": {"actor_id": "reported-executor", "session_id": "shared-with-main"}}} for n in range(2)]
    assert [row["object_ref"] for row in subagent_relations(entries)] == [
        {"type": "executor", "id": "reported-executor"}]


def unknown_tool(name, description):
    return {"name": name, "description": description, "input_schema": {"type": "object"}}


def cc_pair(second_tools, second_messages, **second_extra):
    first = make_step(1, client="claude", version="2.1.280", headers=cc_headers(),
        system="You are Claude Code.", tools=[unknown_tool("Synthesizer", "make fixture sounds")])
    second = make_step(2, client="claude", version="2.1.280", headers=cc_headers(),
        system="You are Claude Code.", tools=second_tools, messages=second_messages, **second_extra)
    return first, second


def test_unknown_builtin_tool_name_still_compares_request_changes():
    """A name outside the verified builtin list keeps its definition.

    The row must report the added tool instead of blanking to unknown."""
    first, second = cc_pair([unknown_tool("Synthesizer", "make fixture sounds"),
                             unknown_tool("BrandNewFutureTool", "new capability")],
        [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"},
         {"role": "user", "content": "again"}])
    assert first.parsed.coverage.state == "partial" and second.parsed.coverage.state == "partial"
    row = changes(second, first, reader_for([first, second]))
    assert row["system_change"] == "same"
    assert row["tools_change"] == "changed"
    assert row["parameter_changes"]["state"] == "same"
    assert row["compared_step_id"] == first.step_id


def test_structural_tool_loss_keeps_only_that_field_unknown():
    """A non-array tools field drops tool evidence, nothing else."""
    first, second = cc_pair("broken-tools", [{"role": "user", "content": "again"}])
    row = changes(second, first, reader_for([first, second]))
    assert row["tools_change"] == "unknown"
    assert row["system_change"] == "same"
    assert row["parameter_changes"]["state"] == "same"
    assert row["compared_step_id"] == first.step_id


def test_incomplete_request_capture_keeps_whole_row_unknown():
    """An unread request body still blocks every request comparison."""
    first, second = cc_pair([unknown_tool("Synthesizer", "make fixture sounds")], [{"role": "user", "content": "again"}])
    interrupted = replace(second, request_capture_state="partial")
    row = changes(interrupted, first, reader_for([first, interrupted]))
    assert row["system_change"] == "unknown" and row["tools_change"] == "unknown"
    assert row["parameter_changes"]["state"] == "unknown"
    assert row["compared_step_id"] is None


def test_response_interruption_still_compares_request_fields():
    """Response-side gaps must not block request-side comparisons."""
    first, second = cc_pair([unknown_tool("Synthesizer", "make fixture sounds")], [{"role": "user", "content": "again"}])
    broken_response = make_step(3, client="claude", version="2.1.280", headers=cc_headers(),
        system="You are Claude Code.", tools=[unknown_tool("Synthesizer", "make fixture sounds")],
        messages=[{"role": "user", "content": "again"}], response=b"not json at all")
    row = changes(broken_response, first, reader_for([first, broken_response]))
    assert row["parse_state"] == "partial"
    assert row["system_change"] == "same" and row["tools_change"] == "same"
    assert row["parameter_changes"]["state"] == "same"
