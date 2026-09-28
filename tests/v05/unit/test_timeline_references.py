"""Server-history identity, explicit trigger structure, and immutable coverage."""
from dataclasses import replace
from uuid import UUID
import json

from ccwa.core.ids import ExchangeKey
from ccwa.protocol.service import parse_exchange
from ccwa.timeline.service import rebuild
from ccwa.timeline.types import Step, TimePoint
from support.protocol_samples import complete_body
from test_protocol import exchange
from test_timeline import make_step
from test_timeline_tools_timing import tool_response, tool_history


def response_step(n, response_id, previous=None, upstream="account", source=1):
    request = {"model": "m", "input": "hello"}
    if previous:
        request["previous_response_id"] = previous
    ex = exchange("responses", request=request, response=complete_body("responses") | {"id": response_id})
    ex = replace(ex, exchange_key=ExchangeKey(UUID(int=source), UUID(int=n + 1000)))
    return Step(parse_exchange(ex), identity_scope="install", upstream_scope=upstream,
                started=TimePoint("r", n * 1_000_000, n * 1000))


def test_server_reference_exact_scope_missing_duplicate_and_unknown_scope():
    first = response_step(1, "r1")
    second = response_step(2, "r2", "r1")
    out = rebuild([first, second])
    relation = out.contexts[second.step_id].relations[0]
    assert relation.confidence == "reported" and relation.state == "accepted"
    duplicate = response_step(3, "r1")
    out = rebuild([first, second, duplicate])
    assert out.contexts[second.step_id].reason == "ambiguous_response_id"
    assert out.contexts[second.step_id].relations[0].state == "candidate"
    out = rebuild([first, replace(second, upstream_scope="different-account")])
    assert out.contexts[second.step_id].reason == "server_history_not_recorded"
    assert out.contexts[second.step_id].relations[0].state == "source_missing"
    out = rebuild([first, replace(second, upstream_scope="unknown")])
    assert out.contexts[second.step_id].reason == "upstream_namespace_missing"


def test_mutual_server_reference_cycles_not_used_as_branch():
    first = response_step(1, "r1", "r2")
    second = response_step(2, "r2", "r1")
    out = rebuild([first, second])
    assert all(r.state == "conflict" for r in out.relations)
    assert all(ctx.reason == "relation_conflict" for ctx in out.contexts.values())
    assert len(out.turns) == 2
    assert all(len(t.step_ids) == 1 and "predecessor_unresolved" in t.coverage for t in out.turns)


def test_opencode_paired_structured_result_can_trigger_but_body_text_cannot():
    response = tool_response()
    response["content"][0]["name"] = "subagent"
    parent = make_step(1, client="opencode", version="2.0.15", headers=(("x-opencode-session", "parent"),), response=response)
    child = make_step(2, client="opencode", version="2.0.15", headers=(("x-opencode-session", "child"), ("x-parent-session-id", "parent")))
    history = tool_history(json.dumps({"sessionID": "child", "status": "completed"}))
    history[1]["content"][0]["name"] = "subagent"
    result = make_step(3, client="opencode", version="2.0.15", headers=(("x-opencode-session", "parent"),), messages=history)
    out = rebuild([parent, child, result])
    triggers = [r for r in out.relations if r.type == "trigger"]
    assert len(triggers) == 1 and triggers[0].from_ref.type == "call"
    assert triggers[0].confidence == "reported"
    # Identical JSON in ordinary user prose has no result-occurrence evidence.
    fake = make_step(4, client="opencode", version="2.0.15", headers=(("x-opencode-session", "parent"),),
                     messages=[{"role": "user", "content": '{"sessionID":"child"}'}])
    out = rebuild([parent, child, fake])
    assert not any(r.type == "trigger" for r in out.relations)


def test_missing_content_keeps_explicit_header_membership():
    step = make_step(1, client="claude", version="2.1.280", headers=(("x-claude-code-session-id", "s"),),
                     system="You are Claude Code.")
    parsed = replace(step.parsed, content=None)
    out = rebuild([replace(step, parsed=parsed)])
    assert out.memberships[step.step_id].client_session_id == "s"
    assert out.classifications[step.step_id].reason == "content_unavailable"
    assert "content_unavailable" in out.coverage["reasons"]
