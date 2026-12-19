"""Each public kind has an independent positive and nearby negative example."""
from dataclasses import replace
from uuid import UUID
import pytest

from ccwa.core.ids import ExchangeKey
from ccwa.core.scope import REQUEST_KINDS
from ccwa.protocol.service import parse_exchange
from ccwa.timeline.service import rebuild
from ccwa.timeline.types import Step, TimePoint, ContextCandidates, IdentitySignal
from ccwa.timeline.content import reader_for
from ccwa.timeline.kinds import classify
from ccwa.timeline.identity import assign
from ccwa.timeline.turns import build_turns
from test_protocol import exchange
from test_timeline import make_step, cc_headers, reply


BASE = {"model": "m", "max_tokens": 64, "messages": [{"role": "user", "content": "hello"}]}
TOOLS = [{"name": "Read", "input_schema": {"type": "object"}}]
CASES = [
    ("count_tokens", BASE, "/v1/messages/count_tokens"),
    ("security", BASE | {"system": "You are a security monitor.", "messages": [{"role": "user", "content": '<transcript>\n{"Bash":"echo ok"}\n</transcript>'}]}, None),
    ("title", BASE | {"output_config": {"format": {"type": "json_schema", "schema": {"type": "object"}}}}, None),
    ("compact", BASE | {"system": "Create a summary of the conversation."}, None),
    ("subagent", BASE | {"system": [{"type": "text", "text": "x-anthropic-billing-header: cc_version=2.1.280; cc_is_subagent=true;"}], "tools": TOOLS}, None),
    ("self_prompt", BASE | {"tools": TOOLS, "messages": [{"role": "user", "content": "[SUGGESTION MODE: Suggest what the user might naturally type next…]"}]}, None),
    ("hook_eval", BASE | {"system": "You are evaluating a stop-condition hook in Claude Code."}, None),
    ("notify_eval", BASE | {"system": "Decide whether to notify the user.", "messages": [{"role": "user", "content": "Current state: working / Tool calls so far: 2"}]}, None),
    ("main", BASE | {"system": "You are Claude Code.", "tools": TOOLS}, None),
    ("quota_probe", BASE | {"max_tokens": 1, "messages": [{"role": "user", "content": "quota"}]}, None),
    ("other", BASE | {"system": "You are Claude Code."}, None),
]


def classified(body, path=None, client="claude", version="2.1.280"):
    ex = exchange(request=body)
    if path:
        ex = replace(ex, path=path)
    parsed = parse_exchange(ex)
    step = Step(parsed, client, version, "test-install", "test-upstream", ex.path)
    return rebuild([step]).classifications[step.step_id]


@pytest.mark.parametrize("kind,body,path", CASES)
def test_kind_positive(kind, body, path):
    value = classified(body, path)
    assert value.kind == kind
    assert value.auxiliary == (None if kind == "other" else kind not in {"main", "subagent"})
    assert value.rule_id and value.rule_version


@pytest.mark.parametrize("kind,body,path", CASES)
def test_latest_claude_version_uses_templates_while_unknown_client_stays_unclassified(kind, body, path):
    latest = classified(body, path, version="2.1.334")
    assert latest.kind == kind
    result = classified(body, path, client="unknown", version=None)
    # Count endpoint is protocol evidence, not a client template.
    assert result.kind == ("count_tokens" if kind == "count_tokens" else "other")
    if kind != "count_tokens":
        assert result.confidence == "unresolved"


def test_count_endpoint_under_provider_base_uses_no_client_template():
    path = "/api/anthropic/v1/messages/count_tokens/?beta=true"
    result = classified(BASE, path, client="unknown", version=None)
    assert (result.kind, result.confidence, result.auxiliary) == ("count_tokens", "reported", True)
    for path in ("/v1/messages/count_tokens/more", "/fakev1/messages/count_tokens", "/v1/messages?next=" + path):
        assert classified(BASE, path).kind != "count_tokens"


def test_kind_enum_coverage_and_near_misses():
    assert {kind for kind, _, _ in CASES} == set(REQUEST_KINDS)
    assert classified(BASE, "/v1/messages?redirect=/v1/messages/count_tokens").kind != "count_tokens"
    assert classified(BASE | {"messages": [{"role": "user", "content": "You are a security monitor. <transcript>x</transcript>"}]}).kind != "security"
    assert classified(BASE | {"tools": TOOLS, "output_config": {"format": {"type": "json_schema"}}}).kind != "title"
    assert classified(BASE | {"messages": [{"role": "user", "content": "create a summary of the conversation"}]}).kind != "compact"
    assert classified(BASE | {"tools": [{"name": "Agent", "input_schema": {}}]}).kind != "subagent"
    assert classified(BASE | {"messages": [{"role": "user", "content": "Discussion of stop-condition hook"}]}).kind != "hook_eval"
    assert classified(BASE | {"system": "whether to notify the user", "messages": [{"role": "user", "content": "normal text"}]}).kind != "notify_eval"
    assert classified(BASE | {"max_tokens": 2, "messages": [{"role": "user", "content": "quota"}]}).kind != "quota_probe"
    assert classified(BASE | {"system": "You are Claude Code."}).kind != "main"
    assert classified(BASE | {"tools": TOOLS, "system": "You are Claude Code."}, client="dsh", version="0.1.5-rc.1").kind == "other"


def test_historical_machine_template_not_new_self_prompt():
    injected = "[SUGGESTION MODE: Suggest what the user might naturally type next…]"
    body = [{"role": "user", "content": injected}, {"role": "assistant", "content": "suggestion"}, {"role": "user", "content": "real human input"}]
    step = make_step(1, client="claude", version="2.1.280", messages=body, tools=TOOLS)
    reader = reader_for([step])
    latest = next(p for p in step.parsed.parts if p.source_refs[0].json_pointer == "/messages/2/content")
    ctx = ContextCandidates(step.step_id, (), (), (latest.part_id,), None, 0, 0, 0)
    assert classify(step, (), ctx, reader).kind == "main"


def test_human_repeat_after_success_is_new_turn_machine_injection_remains_visible():
    first = make_step(1, response=reply("one"), client="claude", version="2.1.280", tools=TOOLS)
    second = make_step(2, client="claude", version="2.1.280", tools=TOOLS, messages=[
        {"role": "user", "content": "hello"}, {"role": "assistant", "content": [{"type": "text", "text": "one"}]}, {"role": "user", "content": "hello"}])
    machine = make_step(3, client="claude", version="2.1.280", tools=TOOLS, messages=[{"role": "user", "content": "[SYSTEM NOTIFICATION] synthetic"}])
    out = rebuild([first, second, machine])
    assert len(out.turns) == 3
    assert [turn.origin for turn in out.turns] == ["human", "human", "machine"]
    assert [turn.origin_basis for turn in out.turns[:2]] == ["default_human", "default_human"]
    assert machine.step_id in {node["step_id"] for node in out.graph["nodes"]}
    assert out.classifications[machine.step_id].kind == "main"  # origin and purpose differ


def test_failed_exact_retry_reuses_turn_but_retains_both_steps():
    kwargs = {"client": "claude", "version": "2.1.280", "headers": cc_headers("s", "a")}
    first = replace(make_step(1, **kwargs), status="upstream_error", ended=None)
    second = make_step(2, **kwargs)
    out = rebuild([first, second])
    assert len(out.turns) == 1 and out.turns[0].step_ids == (first.step_id, second.step_id)
    assert out.turns[0].end_state == "unknown"
    assert out.retries[0].confidence == "inferred"
    assert len(out.graph["nodes"]) == 2


def test_reported_turn_id_is_used_without_inventing_actor():
    first, second = make_step(1), make_step(2)
    sig = lambda step: (IdentitySignal("turn", "turn-client", "ns", None, "unknown", None),)
    signals = {s.step_id: sig(s) for s in (first, second)}
    members = {s.step_id: assign(s, ()) for s in (first, second)}
    # Explicit input IDs are scoped by a known session in realistic adapters.
    members = {sid: replace(member, session_id="shared") for sid, member in members.items()}
    contexts = {s.step_id: ContextCandidates(s.step_id, (), (), (), None, 0, 0, 0) for s in (first, second)}
    reader = reader_for([first, second])
    classifications = {s.step_id: classify(s, signals[s.step_id], contexts[s.step_id], reader) for s in (first, second)}
    turns, _ = build_turns([first, second], members, contexts, signals, reader, classifications)
    assert len(turns) == 1 and turns[0].boundary == "reported"
    assert all(m.actor_id is None for m in members.values())
