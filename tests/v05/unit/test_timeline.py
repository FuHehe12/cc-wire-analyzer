"""Independent annotated cases; synthetic wire evidence, not accuracy claims."""
from dataclasses import replace
from uuid import UUID
import pytest

from ccwa.core.ids import ExchangeKey
from ccwa.protocol.service import parse_exchange
from ccwa.timeline.service import rebuild, apply_commits
from ccwa.timeline.types import Step, TimePoint, ContextBudget
from ccwa.timeline.content import reader_for
from ccwa.timeline.context import ContextIndex, find_predecessors
from support.protocol_samples import complete_body
from test_protocol import exchange


def make_step(n, *, protocol="messages", messages=None, response=None, headers=(), client="unknown",
              version=None, source=1, model="m", system=None, tools=None, started=None, **kwargs):
    request = {"model": model, "messages" if protocol != "responses" else "input":
               messages if messages is not None else [{"role": "user", "content": "hello"}]}
    if protocol == "messages":
        request["max_tokens"] = 64
    if system is not None:
        request["system" if protocol == "messages" else "instructions"] = system
    if tools is not None:
        request["tools"] = tools
    ex = exchange(protocol, request=request, response=response)
    key = ExchangeKey(UUID(int=source), UUID(int=n + 1000))
    ex = replace(ex, exchange_key=key, request_headers=tuple(headers), upstream="https://synthetic.invalid")
    parsed = parse_exchange(ex)
    start = started or TimePoint("run", n * 1_000_000_000, n * 1_000_000)
    return Step(parsed, client, version, "test-installation", "synthetic-account", ex.path,
                kwargs.pop("day", "2026-09-27"), start,
                TimePoint(start.run_id, start.mono_ns + 10_000_000, start.utc_us),
                TimePoint(start.run_id, start.mono_ns + 10_000_000, start.utc_us),
                ended=TimePoint(start.run_id, start.mono_ns + 100_000_000, start.utc_us),
                arrivals=((2, TimePoint(start.run_id, start.mono_ns + 80_000_000, start.utc_us)),),
                status="ok", **kwargs)


def reply(text):
    return complete_body("messages") | {"content": [{"type": "text", "text": text}]}


def cc_headers(session="s", actor=None):
    result = [("X-Claude-Code-Session-Id", session)]
    if actor:
        result.append(("X-Claude-Code-Agent-Id", actor))
    return tuple(result)


@pytest.mark.parametrize("client,version,headers", [
    ("claude", "2.1.280", cc_headers()),
    ("opencode", "2.0.15", (("x-opencode-session", "s"),)),
    ("dsh", "0.1.5-rc.1", (("x-deepseek-harness-session-id", "s"),)),
])
def test_explicit_session_cross_day_model_protocol_stable(client, version, headers):
    first = make_step(1, client=client, version=version, headers=headers, day="2026-09-26")
    second = make_step(2, protocol="chat", client=client, version=version, headers=headers, model="new")
    third = make_step(3, protocol="responses", client=client, version=version, headers=headers)
    result = rebuild([third, first, second])
    members = [result.memberships[s.step_id] for s in (first, second, third)]
    assert len({m.session_id for m in members}) == 1
    assert all(m.client_session_id == "s" and m.confidence == "reported" for m in members)
    assert result.sessions[0]["step_count"] == 3
    assert result.sessions[0]["coverage"]["days"] == ("2026-09-26", "2026-09-27")
    if client != "opencode":
        assert all(m.actor_id is None for m in members)


def test_sources_and_installation_scopes_do_not_merge_equal_session_ids():
    first = make_step(1, headers=cc_headers(), client="claude", version="2.1.280")
    second = make_step(2, source=2, headers=cc_headers(), client="claude", version="2.1.280")
    third = replace(make_step(3, headers=cc_headers(), client="claude", version="2.1.280"), identity_scope="another-installation")
    out = rebuild([first, second, third])
    assert len({m.session_id for m in out.memberships.values()}) == 3


def test_no_private_headers_context_is_candidate_not_session_or_actor():
    first = make_step(1, response=reply("one"))
    second = make_step(2, messages=[{"role": "user", "content": "hello"}, {"role": "assistant", "content": [{"type": "text", "text": "one"}]}, {"role": "user", "content": "again"}])
    out = rebuild([first, second])
    assert out.contexts[second.step_id].predecessors == (first.step_id,)
    assert out.contexts[second.step_id].reason is None
    assert all(m.session_id is None and m.actor_id is None for m in out.memberships.values())
    assert len({m.candidate_group_id for m in out.memberships.values()}) == 1
    assert next(iter(out.memberships.values())).candidate_group_id is not None
    assert out.relations[0].confidence == "inferred"
    assert len(out.turns) == 2


def test_copied_history_two_predecessors_never_choose_latest():
    first = make_step(1, response=reply("one"))
    copied = make_step(2, response=reply("one"))
    third = make_step(3, messages=[{"role": "user", "content": "hello"}, {"role": "assistant", "content": [{"type": "text", "text": "one"}]}, {"role": "user", "content": "again"}])
    out = rebuild([first, copied, third])
    ctx = out.contexts[third.step_id]
    assert set(ctx.predecessors) == {first.step_id, copied.step_id}
    assert ctx.reason == "ambiguous_history"
    assert all(r.state == "candidate" for r in ctx.relations)
    turn = next(t for t in out.turns if third.step_id in t.step_ids)
    assert turn.step_ids == (third.step_id,) and turn.boundary == "unresolved"
    assert "predecessor_unresolved" in turn.coverage


def cumulative_steps(count=6):
    """Known input boundaries from a synthetic client, independent of inference."""
    messages, steps = [], []
    for number in range(count):
        messages.append({"role": "user", "content": f"independent request {number + 1}"})
        steps.append(make_step(number + 1, messages=list(messages), response=reply("same answer"),
                               headers=cc_headers(), client="claude", version="2.1.280"))
        messages.append({"role": "assistant", "content": "same answer"})
    return steps


def test_six_cumulative_inputs_have_six_turns_and_immediate_predecessors():
    steps = cumulative_steps()
    result = rebuild(steps)
    assert result.sessions[0]["turn_count"] == 6
    assert len(result.turns) == 6
    assert {tuple(turn.step_ids) for turn in result.turns} == {(step.step_id,) for step in steps}
    for previous, current in zip(steps, steps[1:]):
        context = result.contexts[current.step_id]
        assert context.predecessors == (previous.step_id,)
        assert context.reason is None and len(context.new_input_part_ids) == 1


def test_longest_copied_histories_stay_ambiguous_and_shorter_ancestors_do_not_compete():
    first, second, current = cumulative_steps(3)
    copied = replace(second, parsed=replace(second.parsed,
                     exchange_key=ExchangeKey(UUID(int=1), UUID(int=9000))))
    result = rebuild([first, second, copied, current])
    context = result.contexts[current.step_id]
    assert context.reason == "ambiguous_history"
    assert set(context.predecessors) == {second.step_id, copied.step_id}


def test_one_candidate_budget_can_confirm_longest_exact_nested_history():
    steps = cumulative_steps()
    result = find_predecessors(steps[-1], ContextIndex(steps, reader_for(steps)),
                               ContextBudget(candidates=1))
    assert result.reason is None and result.predecessors == (steps[-2].step_id,)
    assert result.examined == 1 and result.remaining == 0


def test_candidate_budget_never_promotes_scanned_one_as_unique():
    prior = [make_step(i, response=reply("one")) for i in range(1, 5)]
    current = make_step(5, messages=[{"role": "user", "content": "hello"}, {"role": "assistant", "content": [{"type": "text", "text": "one"}]}])
    reader = reader_for(prior + [current])
    result = find_predecessors(current, ContextIndex(prior + [current], reader), ContextBudget(candidates=1))
    assert result.reason == "candidate_budget_exceeded" and result.remaining == 3
    assert result.relations[0].state == "candidate"
    empty = find_predecessors(current, ContextIndex(prior + [current], reader), ContextBudget(text_bytes=1))
    assert empty.remaining == 4 and empty.predecessors == ()


def test_hash_equality_is_not_content_proof():
    first = make_step(1, response=reply("one"))
    current = make_step(2, messages=[{"role": "user", "content": "hello"}, {"role": "assistant", "content": [{"type": "text", "text": "one"}]}])
    # Corrupt only actual bytes behind a matching hash/length descriptor.
    normal = reader_for([first, current])
    first_response = first.parsed.response.candidates[0].containers[0].part_ids[0]
    target = next(p.payload["content"] for p in first.parsed.parts if p.part_id == first_response)
    reader = lambda ref: b"two" if ref.read_ref == target.read_ref else normal(ref)
    context = find_predecessors(current, ContextIndex([first, current], reader))
    assert context.predecessors == () and context.reason == "context_break"


def test_opencode_parent_session_is_not_a_tool_trigger_and_missing_version_degrades():
    parent = make_step(1, client="opencode", version="2.6.1", headers=(("x-opencode-session-id", "p"),))
    child = make_step(2, client="opencode", version="2.6.1", headers=(("x-opencode-session-id", "c"), ("x-opencode-parent-session-id", "p")))
    result = rebuild([parent, child])
    parent_edges = [r for r in result.relations if r.type == "parent_session"]
    assert len(parent_edges) == 1 and parent_edges[0].state == "accepted"
    assert not any(r.type == "trigger" for r in result.relations)
    out = rebuild([parent, replace(child, client_version=None)])
    assert any(r.type == "parent_session" and r.state == "candidate" for r in out.relations)
    assert out.memberships[child.step_id].actor_id is None


def test_conflicting_explicit_identity_is_unresolved():
    step = make_step(1, client="claude", version="2.1.280", headers=cc_headers("a") + cc_headers("b"))
    out = rebuild([step])
    assert out.memberships[step.step_id].session_id is None
    assert out.classifications[step.step_id].kind == "other"
    assert out.classifications[step.step_id].reason == "conflicting_identity"


def test_same_rules_rebuild_exact_and_old_result_unchanged():
    first = make_step(1, client="dsh", version="0.1.5-rc.1", headers=(("x-deepseek-harness-session-id", "s"),))
    old = rebuild([first])
    frozen = old.to_dict()
    new = rebuild([first, make_step(2)])
    assert old.to_dict() == frozen == rebuild([first]).to_dict()
    assert new.coverage["total_steps"] == 2 and old.coverage["total_steps"] == 1


def test_incremental_invalidation_transitive_and_rebuild_budget():
    assert apply_commits(["a"], {"a": ["b"], "b": ["c"], "c": ["a"]})["affected_steps"] == ("a", "b", "c")
    assert apply_commits(["a"], {"a": ["b"]}, maximum=1)["mode"] == "rebuild"
    assert apply_commits(["a"], {}, rule_version_changed=True)["reason"] == "rule_changed"


def test_dsh_parent_session_and_compact_headers_follow_explicit_evidence():
    parent = make_step(1, client="dsh", version="0.3.0-rc.4",
        headers=(("x-deepseek-harness-session-id", "root"),))
    child = make_step(2, client="dsh", version="0.3.0-rc.4",
        headers=(("x-deepseek-harness-session-id", "child"),
                 ("x-deepseek-harness-parent-session-id", "root")))
    compact = make_step(3, client="dsh", version="0.3.0-rc.4",
        headers=(("x-deepseek-harness-session-id", "root"),
                 ("x-deepseek-harness-compact", "1")))
    self_parent = make_step(4, client="dsh", version="0.3.0-rc.4",
        headers=(("x-deepseek-harness-session-id", "loop"),
                 ("x-deepseek-harness-parent-session-id", "loop")))
    result = rebuild([parent, child, compact, self_parent])
    assert result.classifications[child.step_id].kind == "subagent"
    assert result.classifications[compact.step_id].kind == "compact"
    assert compact.step_id not in {sid for turn in result.turns for sid in turn.step_ids}
    accepted_parent = [r for r in result.relations if r.type == "parent_session" and r.state == "accepted"]
    assert len(accepted_parent) == 1
    assert accepted_parent[0].to_ref.id == result.memberships[child.step_id].session_id
    loop_edges = [r for r in result.relations if r.type == "parent_session" and r.to_ref.id == result.memberships[self_parent.step_id].session_id]
    assert all(r.state == "candidate" for r in loop_edges)
    unversioned = rebuild([parent, replace(child, client_version=None), replace(compact, client_version=None)])
    assert unversioned.classifications[compact.step_id].kind == "other"
    assert all(r.state == "candidate" for r in unversioned.relations if r.type == "parent_session")
