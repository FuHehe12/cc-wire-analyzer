"""Counterexamples with synthetic records, not current-client accuracy."""
from dataclasses import replace
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from ccwa.query.timeline_projection import subagent_relations
from ccwa.timeline.service import rebuild
from ccwa.protocol.types import to_dict
from test_timeline import make_step
from test_timeline_review import run, loop
from test_timeline_store import system, record, publish, read
from test_timeline_tools_timing import tool_response, tool_history


def entry(step_id, *, actor=None, session="session", edges=(), evidence=()):
    return {"timeline": {"step_id": step_id, "edges": list(edges),
        "classification": {"kind": "subagent"}, "membership": {
            "actor_id": actor, "session_id": session, "evidence": list(evidence)}}}


def test_known_opencode_session_trigger_has_no_duplicate_unknown_executor(run):
    response = tool_response()
    response["content"][0]["name"] = "subagent"
    parent = make_step(1, client="opencode", version="2.0.15",
        headers=(("x-opencode-session", "parent"),), response=response)
    child = make_step(2, client="opencode", version="2.0.15",
        headers=(("x-opencode-session", "child"), ("x-parent-session-id", "parent")))
    history = tool_history(json.dumps({"sessionID": "child", "status": "completed"}))
    history[1]["content"][0]["name"] = "subagent"
    result = make_step(3, client="opencode", version="2.0.15",
        headers=(("x-opencode-session", "parent"),), messages=history)
    steps = [parent, child, result]
    built = rebuild(steps)
    relations = [to_dict(relation) for relation in built.relations]
    rows = subagent_relations([{"timeline": item if "edges" in item else item | {
        "edges": relations, "membership": to_dict(built.memberships[item["step_id"]])}}
                              for item in run(steps)])
    assert any(row["kind"] == "relation" and row["relation"]["type"] == "trigger" for row in rows)
    assert all(row["kind"] == "relation" for row in rows)


def test_120_actorless_requests_are_bounded_request_group_not_120_agents():
    rows = subagent_relations([entry(f"st_{n:045d}") for n in range(120)])
    assert len(rows) == 1
    group = rows[0]
    assert group["kind"] == "unresolved_requests"
    assert group["session_id"] == "session"
    assert group["step_count"] == 120 and group["agent_count"] is None
    assert len(group["step_refs"]) == 16 and group["step_refs_truncated"] is True
    assert group["reason"] == "executor_identity_missing"
    assert len(json.dumps(rows).encode()) < 4096


def test_unknown_requests_never_merge_distinct_reported_sessions():
    rows = subagent_relations([entry("one", session="a"), entry("two", session="b"),
                              entry("one", session="a")])
    assert {row["session_id"]: row["step_count"] for row in rows} == {"a": 1, "b": 1}
    assert all(row["agent_count"] is None and not row["step_refs_truncated"] for row in rows)


def test_actorless_group_keeps_all_requests_queryable_with_bounded_pages(system):
    handles = [record(system, stamp=1780185599000000 + index, request={
        "model": "synthetic", "max_tokens": 20,
        "system": "x-anthropic-billing-header: cc_version=2.1.280; cc_is_subagent=true;",
        "messages": [{"role": "user", "content": f"task-{index}"}]}) for index in range(24)]
    publish(system)
    sid = read(system)["data"]["items"][0]["session_id"]
    relation_page = read(system, "sessions.timeline", {"fields": "relations", "max_bytes": 16384}, {"id": sid})
    group, = relation_page["data"]["items"]
    assert group["session_id"] == sid and group["step_count"] == 24
    assert group["agent_count"] is None and group["step_refs_truncated"]
    assert len(group["step_refs"]) == 16
    assert len(json.dumps(relation_page).encode()) <= 16384
    params, seen, pages = {"limit": 5, "max_bytes": 16384}, set(), 0
    while True:
        page = read(system, "sessions.timeline", params, {"id": sid})
        seen.update(node["step_id"] for node in page["data"]["nodes"])
        assert len(json.dumps(page).encode()) <= 16384
        pages += 1
        if not page["next"]["page"]:
            break
        assert pages < 24
        cursor = parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]
        params = {"cursor": cursor}
    assert pages > 1 and seen == {handle.step_id for handle in handles}
    assert {ref["id"] for ref in group["step_refs"]} <= seen


def test_shared_session_does_not_make_separate_actors_the_trigger_target():
    trigger = {"relation_id": "t", "type": "trigger", "state": "accepted",
        "from_ref": {"type": "call", "id": "call"}, "to_ref": {"type": "session", "id": "session"}}
    rows = subagent_relations([entry("one", actor="actor-a", edges=[trigger]),
                              entry("two", actor="actor-b")])
    unknown = [row["object_ref"]["id"] for row in rows if row["kind"] == "unresolved"]
    assert unknown == ["actor-a", "actor-b"]


def test_equal_string_of_wrong_object_type_does_not_resolve_executor():
    trigger = {"relation_id": "t", "type": "trigger", "state": "accepted",
        "from_ref": {"type": "call", "id": "call"}, "to_ref": {"type": "session", "id": "same"}}
    rows = subagent_relations([entry("one", actor="same", session="unrelated", edges=[trigger])])
    assert any(row.get("object_ref") == {"type": "executor", "id": "same"} for row in rows)


@pytest.mark.parametrize("parent_type,target_type,state,missing", [
    ("parent_executor", "executor", "accepted", ["trigger"]),
    ("parent_session", "executor", "accepted", ["parent_executor", "trigger"]),
    ("parent_executor", "session", "accepted", ["parent_executor", "trigger"]),
    ("parent_executor", "executor", "ambiguous", ["parent_executor", "trigger"]),
])
def test_missing_parent_evidence_is_separate_from_missing_trigger(parent_type, target_type, state, missing):
    edge = {"relation_id": "parent", "type": parent_type, "state": state,
        "from_ref": {"type": "executor", "id": "parent"},
        "to_ref": {"type": target_type, "id": "child"}}
    rows = subagent_relations([entry("one", actor="child", edges=[edge]),
                              entry("two", actor="child")])
    child, = [row for row in rows if row.get("object_ref") == {"type": "executor", "id": "child"}]
    assert child["missing_relations"] == missing
    assert child["reason"] == "trigger_not_recorded"


@pytest.mark.parametrize("text", [
    "<system-reminder>unfinished",
    "<system-reminder>outer quotes <system-reminder> literal text</system-reminder>",
    "<system-reminder>first</system-reminder>literal </system-reminder> text",
])
def test_ambiguous_reminder_content_is_retained_without_asserting_human(run, text):
    rows = run(loop(initial=text, size=3))
    assert all(row["turn"] for row in rows)
    assert rows[0]["turn"]["origin"] == "unknown"
    assert rows[0]["turn"]["origin_basis"] == "ambiguous_client_wrapper"
    assert rows[0]["turn"]["input_refs"]


def test_unidentified_client_does_not_assert_each_tool_step_is_a_human_turn(run):
    rows = run([replace(step, client="unknown", client_version=None) for step in loop(reminder=True, size=3)])
    assert all(row["classification"]["kind"] == "other" for row in rows)
    assert all(row["turn"]["origin"] == "unknown" for row in rows)
    assert all(row["turn"]["origin_basis"] == "client_rules_unverified" for row in rows)
    latest = run([replace(step, client_version="2.1.334") for step in loop(reminder=True, size=3)])
    assert latest[0]["turn"]["origin"] == "human"
