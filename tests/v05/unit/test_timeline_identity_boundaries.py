"""SEQ-01/02: copied context never overrides explicit turn ownership."""
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest

from test_timeline import make_step, reply
from test_timeline_review import run
from test_timeline_store import system, record, publish, read


def chain(identities, *, compact=False):
    messages, steps = [{"role": "user", "content": "read synthetic fixture"}], []
    for number, (session, actor) in enumerate(identities, 1):
        headers = tuple((name, value) for name, value in (
            ("x-claude-code-session-id", session), ("x-claude-code-agent-id", actor)) if value is not None)
        call = {"type": "tool_use", "id": f"call-{number}", "name": "Read",
                "input": {"file_path": f"fixture-{number}.txt"}}
        response = reply("done") if number == len(identities) else reply("") | {
            "content": [call], "stop_reason": "tool_use"}
        if compact and number == len(identities):
            messages = [{"role": "user", "content": "condensed synthetic history"}, *messages[-2:]]
        steps.append(make_step(number, client="claude_code", version="2.1.296", headers=headers,
                               messages=list(messages), response=response))
        messages.extend([{"role": "assistant", "content": [call]}, {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call["id"], "content": f"result-{number}"}]}])
    return steps


@pytest.mark.parametrize("identities", [
    [("s", "a"), ("s", "b")],
    [("s", "a"), ("other", "a")],
    [("s", None), ("other", None)],
    [("s", "a"), ("other", "b")],
])
def test_copied_context_keeps_different_known_identity_unresolved(run, identities):
    steps = chain(identities)
    rows = run(steps)
    assert rows[0]["turn"] is not None
    # The exact history relation remains valid evidence of copied context.
    assert rows[1]["context"]["reason"] is None
    assert rows[1]["context"]["predecessors"] == [steps[0].step_id]
    assert rows[1]["turn"] is None


@pytest.mark.parametrize("identities", [
    [("s", "a"), ("s", "a")],
    [("s", None), ("s", None)],
    [(None, None), (None, None)],
    [("s", "a"), ("s", None)],
    [("s", None), ("s", "a")],
    [("s", "a"), (None, "a")],
])
def test_unique_context_without_identity_contradiction_still_continues(run, identities):
    rows = run(chain(identities))
    assert all(row["turn"] is not None for row in rows)
    assert len({row["turn"]["turn_id"] for row in rows}) == 1


@pytest.mark.parametrize("identities", [
    [("s", "a"), ("s", None), ("s", "b")],
    [("s", "a"), (None, "a"), ("other", "a")],
    [("s", None), ("s", "a"), ("s", None), ("s", "b")],
])
def test_missing_identity_cannot_bridge_two_known_turn_owners(run, identities):
    rows = run(chain(identities))
    assert all(row["turn"] is not None for row in rows[:-1])
    assert len({row["turn"]["turn_id"] for row in rows[:-1]}) == 1
    assert rows[-1]["context"]["reason"] is None
    assert rows[-1]["turn"] is None


@pytest.mark.parametrize("session,continues", [("s", True), ("other", False)])
def test_tool_result_fallback_respects_explicit_session(run, session, continues):
    rows = run(chain([("s", "a"), (session, "a")], compact=True))
    assert rows[-1]["context"]["reason"] == "context_break"
    assert (rows[-1]["turn"] is not None) == continues
    if continues:
        assert rows[-1]["turn"]["turn_id"] == rows[0]["turn"]["turn_id"]
        assert "tool_result_continuation" in rows[-1]["turn"]["coverage"]


@pytest.mark.parametrize("session,expected_turns", [("s", 1), ("other", 2)])
def test_retry_with_same_actor_does_not_cross_reported_session(run, session, expected_turns):
    def attempt(number, current_session):
        return make_step(number, client="claude_code", version="2.1.296",
            headers=(("x-claude-code-session-id", current_session), ("x-claude-code-agent-id", "a")))
    rows = run([replace(attempt(1, "s"), status="network_error", ended=None), attempt(2, session)])
    assert all(row["turn"] is not None for row in rows)
    assert len({row["turn"]["turn_id"] for row in rows}) == expected_turns


def test_retries_keep_separate_known_sessions_after_an_incomplete_header(run):
    steps = []
    for number, session in enumerate(("s", None, "other", "other"), 1):
        headers = [("x-claude-code-agent-id", "a")]
        if session:
            headers.append(("x-claude-code-session-id", session))
        step = make_step(number, client="claude_code", version="2.1.296", headers=headers)
        steps.append(replace(step, status="network_error", ended=None) if number < 4 else step)
    rows = run(steps)
    ids = [row["turn"]["turn_id"] for row in rows]
    assert ids[0] == ids[1] and ids[2] == ids[3] and ids[0] != ids[2]


@pytest.mark.parametrize("identities,compact", [
    ([("s", "a"), ("s", "b")], False),
    ([("s", "a"), ("other", "a")], False),
    ([("s", "a"), ("s", None), ("s", "b")], False),
    ([("s", "a"), ("other", "a")], True),
])
def test_complete_projection_remains_equal_between_engines(tmp_path, identities, compact):
    from test_timeline_indexed import compare
    compare(tmp_path, chain(identities, compact=compact))


@pytest.mark.parametrize("session,actor", [("s", "b"), ("other", "a")])
def test_query_keeps_unassigned_steps_visible_without_foreign_turn_input(system, session, actor):
    initial = [{"role": "user", "content": "read synthetic fixture"}]
    call = {"type": "tool_use", "id": "call", "name": "Read", "input": {"file_path": "fixture.txt"}}
    first = record(system, actor="a", request={"model": "synthetic", "max_tokens": 20, "messages": initial},
        response=reply("") | {"model": "synthetic", "content": [call], "stop_reason": "tool_use"})
    second = record(system, session=session, actor=actor, stamp=1780185600000000,
        request={"model": "synthetic", "max_tokens": 20, "messages": initial + [
            {"role": "assistant", "content": [call]}, {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "call", "content": "synthetic result"}]}]})
    publish(system)
    summary, = read(system, params={"client_session_id": session})["data"]["items"]
    sid = summary["session_id"]
    assert summary["turn_count"] == (1 if session == "s" else 0)
    assert summary["coverage"]["unresolved_turn_steps"] == 1
    params, unresolved, turns = {"session": sid, "limit": 1}, [], []
    while True:
        page = read(system, "sessions.get", params, {"id": sid})
        turns.extend(page["data"]["turns"])
        unresolved.extend(page["data"]["unresolved_step_ids"])
        if not page["next"]["page"]:
            break
        params = {"cursor": parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]}
    assert unresolved == [second.step_id]
    assert all(second.step_id not in turn["step_ids"] for turn in turns)
    params, nodes = {"session": sid, "limit": 1}, []
    while True:
        page = read(system, "sessions.timeline", params, {"id": sid})
        nodes.extend(page["data"]["nodes"])
        if not page["next"]["page"]:
            break
        params = {"cursor": parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]}
    assert {node["step_id"] for node in nodes} == ({first.step_id, second.step_id} if session == "s" else {second.step_id})
    assert next(node for node in nodes if node["step_id"] == second.step_id)["turn_id"] is None
