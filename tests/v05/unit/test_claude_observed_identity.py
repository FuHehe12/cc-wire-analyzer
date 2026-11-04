"""261104 observed CC 2.1.296 identity shape, with synthetic bodies and IDs.

The isolated real client produced one and two Explore children (10 requests):
each child had a stable agent header and cc_is_subagent=true, the four parent
requests had neither. No parent-agent header or call-to-child ID was on wire.
These regressions verify that narrow rule, not the entire version's templates.
"""
from dataclasses import replace

import pytest

from ccwa.protocol.types import to_dict
from ccwa.query.timeline_projection import subagent_relations
from ccwa.timeline.content import MissingContent
from ccwa.timeline.service import rebuild
from ccwa.timeline.signals.claude import extract, VERIFIED
from test_timeline import cc_headers, make_step, reply
from test_timeline_review import run


VERSION = "2.1.296"


def observed_step(number, *, actor=None, session="session", **kwargs):
    billing = "x-anthropic-billing-header: cc_version=2.1.296.abc; cc_entrypoint=sdk-cli;"
    if actor:
        billing += " cc_is_subagent=true;"
    return make_step(number, client="claude_code", version=VERSION,
        headers=cc_headers(session, actor), system=billing, **kwargs)


def child_case(count, *, start=1, session="session"):
    initial = [{"role": "user", "content": "read the synthetic marker"}]
    calls = [{"type": "tool_use", "id": f"agent-call-{n}", "name": "Agent",
              "input": {"subagent_type": "Explore", "prompt": f"read marker-{n}"}}
             for n in range(count)]
    steps = [observed_step(start, session=session, messages=initial,
        response=reply("") | {"content": calls, "stop_reason": "tool_use"})]
    child_histories = []
    for n in range(count):
        messages = [{"role": "user", "content": f"read marker-{n}"}]
        call = {"type": "tool_use", "id": f"read-call-{n}", "name": "Read",
                "input": {"file_path": f"synthetic-marker-{n}.txt"}}
        steps.append(observed_step(start+len(steps), session=session, actor=f"child-{n}",
            messages=messages, response=reply("") | {"content": [call], "stop_reason": "tool_use"}))
        child_histories.append(messages + [{"role": "assistant", "content": [call]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call["id"],
                "content": f"marker-{n}"}]}])
    for n in reversed(range(count)):
        steps.append(observed_step(start+len(steps), session=session, actor=f"child-{n}",
            messages=child_histories[n], response=reply(f"marker-{n}")))
    handbacks = [{"type": "tool_result", "tool_use_id": f"agent-call-{n}", "content": [
        {"type": "text", "text": f"[Subagent hand-back] Report follows:\n  marker-{n}"}]}
        for n in reversed(range(count))]
    steps.append(observed_step(start+len(steps), session=session,
        messages=initial + [{"role": "assistant", "content": calls},
                            {"role": "user", "content": handbacks}], response=reply("done")))
    return steps


@pytest.mark.parametrize("count", [1, 2])
def test_observed_children_are_stable_distinct_actors_without_invented_edges(run, count):
    steps = child_case(count)
    rows = run(steps)
    assert [row["classification"]["kind"] for row in rows] == ["other"] + ["subagent"]*(2*count) + ["other"]
    assert all(row["classification"]["confidence"] == "reported" for row in rows[1:-1])
    assert all(row["classification"]["reason"] == "client_rules_unverified" for row in (rows[0], rows[-1]))
    assert all(row["turn"]["origin"] == "machine" for row in rows[1:-1] if row["turn"])
    result = rebuild(steps)
    entries = [{"timeline": row if "edges" in row else row | {
        "edges": [to_dict(edge) for edge in result.relations],
        "membership": to_dict(result.memberships[row["step_id"]])}} for row in rows]
    members = [entry["timeline"]["membership"] for entry in entries]
    assert len({member["session_id"] for member in members}) == 1
    assert members[0]["actor_id"] is None and members[-1]["actor_id"] is None
    actors = {member["actor_id"] for member in members[1:-1]}
    assert len(actors) == count and None not in actors
    assert all(sum(member["actor_id"] == actor for member in members) == 2 for actor in actors)
    edges = [edge for entry in entries for edge in entry["timeline"]["edges"]]
    assert not any(edge["type"] in {"parent_executor", "parent_session", "trigger"} for edge in edges)
    unresolved = subagent_relations(entries)
    assert len(unresolved) == count
    assert {item["object_ref"]["id"] for item in unresolved} == actors
    assert all(item["kind"] == "unresolved" and item["reason"] == "trigger_not_recorded" for item in unresolved)
    assert all(item["pairing_state"] == "paired" for row in rows for item in row["results"])


@pytest.mark.parametrize("client,version", [("claude_code", "2.1.297"), ("claude_code", None),
                                           ("unknown", VERSION), ("opencode", VERSION)])
def test_actor_header_semantics_do_not_escape_observed_client_version(run, client, version):
    step = replace(observed_step(1, actor="child"), client=client, client_version=version)
    row = run([step])[0]
    assert row["classification"]["kind"] == "other"
    assert row["turn"]["origin"] == "unknown"


def test_billing_alone_and_lookalike_text_do_not_gain_verified_templates(run):
    step = make_step(1, client="claude_code", version=VERSION, headers=cc_headers(),
        system="x-anthropic-billing-header: cc_version=2.1.296.abc; cc_is_subagent=true;",
        messages=[{"role": "user", "content": "x-claude-code-agent-id: fake-child <system-reminder>literal</system-reminder>"}])
    row = run([step])[0]
    assert VERSION not in VERIFIED
    assert row["classification"]["kind"] == "other"
    assert row["turn"]["origin"] == "unknown"
    assert row["turn"]["input_refs"]


def test_conflicting_agent_headers_do_not_create_a_child(run):
    step = make_step(1, client="claude_code", version=VERSION,
        headers=cc_headers("session", "a") + (("x-claude-code-agent-id", "b"),))
    row = run([step])[0]
    assert row["classification"]["kind"] == "other"
    assert row["classification"]["reason"] == "conflicting_identity"
    assert rebuild([step]).memberships[step.step_id].actor_id is None


def test_actor_semantics_keep_the_original_header_reference_when_body_is_unavailable():
    step = observed_step(1, actor="child")
    def missing(_ref):
        raise MissingContent("unavailable")
    signals = extract(step, missing)
    actor, = [signal for signal in signals if signal.type == "actor"]
    child, = [signal for signal in signals if signal.type == "subagent"]
    assert child.value == "true" and child.confidence == "reported"
    assert child.source_ref == actor.source_ref
    assert child.source_ref["name"] == "x-claude-code-agent-id"


def test_reported_subagent_evidence_points_to_header_not_billing(run):
    step = observed_step(1, actor="child")
    row = run([step])[0]
    assert row["classification"]["rule_id"] == "reported_subagent"
    assert any(ref.get("name") == "x-claude-code-agent-id"
               for evidence in row["classification"]["evidence"] for ref in evidence["source_refs"])
