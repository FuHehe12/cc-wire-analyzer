"""Stable thread addresses preserve observed identity and relationship limits."""
from dataclasses import replace

import pytest

from ccwa.protocol.types import to_dict
from ccwa.store.timeline_spool import TimelineSpool
from ccwa.timeline import types
from ccwa.timeline.codec import encode, decode
from ccwa.timeline.content import reader_for
from ccwa.timeline.indexed import rebuild as indexed_rebuild, projection
from ccwa.timeline.service import rebuild
from ccwa.timeline.threads import build as build_threads
from ccwa.timeline.types import Relation, ObjectRef, Evidence
from test_timeline import make_step, cc_headers, reply
from test_claude_observed_identity import child_case


@pytest.fixture(params=["reference", "indexed"])
def thread_rows(request, tmp_path):
    def run(steps):
        if request.param == "reference":
            return to_dict(rebuild(steps).thread_by_step)
        with TimelineSpool(tmp_path, encode, decode) as work:
            for step in steps:
                work.add_step(step)
            indexed_rebuild(work, reader_for(steps))
            return {step.step_id: projection(work, step)["thread"] for step in steps}
    return run


def claude(number, *, session="session", actor=None, **kwargs):
    return make_step(number, client="claude_code", version="2.1.296",
                     headers=cc_headers(session, actor), **kwargs)


def opencode(number, session, parent=None):
    headers = [("x-opencode-session", session)]
    if parent:
        headers.append(("x-parent-session-id", parent))
    return make_step(number, client="opencode", version="2.0.15", headers=tuple(headers))


def test_children_share_native_session_but_have_independent_thread_addresses(thread_rows):
    steps = child_case(2)
    rows = thread_rows(steps)
    parent = rows[steps[0].step_id]
    first, second = (rows[steps[n].step_id] for n in (1, 2))
    assert len({parent["thread_id"], first["thread_id"], second["thread_id"]}) == 3
    assert parent["identity_state"] == "session_scope"
    assert "executor_identity_missing" in parent["reasons"]
    assert rows[steps[-1].step_id]["thread_id"] == parent["thread_id"]
    assert rows[steps[4].step_id]["thread_id"] == first["thread_id"]
    assert rows[steps[3].step_id]["thread_id"] == second["thread_id"]
    for child in (first, second):
        assert child["identity_state"] == "reported"
        assert child["parent_thread_ids"] == child["ancestor_thread_ids"] == []
        assert "parent_thread_not_recorded" in child["reasons"]
        assert "thread_trigger_not_recorded" in child["reasons"]
        assert {ref["type"] for ref in child["native_refs"]} == {"session", "actor"}
        assert all(ref["source_refs"] for ref in child["native_refs"])


def test_thread_identity_survives_rule_upgrade_and_input_reordering(thread_rows, monkeypatch):
    steps = [claude(1, actor="child"), claude(2, actor="child", day="2026-09-28")]
    initial = thread_rows(steps)
    monkeypatch.setattr(types, "RULE_VERSION", "future-rule-revision")
    changed = thread_rows(list(reversed(steps)))
    assert {row["thread_id"] for row in initial.values()} == {row["thread_id"] for row in changed.values()}
    assert len({row["thread_id"] for row in changed.values()}) == 1


def test_thread_identity_survives_codec_restore_client_alias_and_transport_change(thread_rows):
    original = claude(1, actor="child")
    restored = decode(encode(original))
    alias = replace(claude(2, actor="child", protocol="chat", model="different"), client="claude",
                    upstream_scope="different-route", day="2026-09-28")
    rows = thread_rows([restored, alias])
    assert rows[original.step_id]["thread_id"] == rows[alias.step_id]["thread_id"]
    assert rows[alias.step_id]["native_refs"][0]["client"] == "claude_code"


def test_native_id_scope_source_client_and_session_keep_actors_separate(thread_rows):
    steps = [claude(1, actor="a"), claude(2, actor="a", session="other"),
             claude(3, actor="a", source=2),
             replace(claude(4, actor="a"), identity_scope="other-installation"),
             opencode(5, "session")]
    rows = thread_rows(steps)
    assert len({row["thread_id"] for row in rows.values()}) == len(steps)


def test_missing_namespace_remains_visible_without_splitting_days(thread_rows):
    steps = [replace(claude(1, actor="a"), identity_scope=None),
             replace(claude(2, actor="a", day="2026-09-28"), identity_scope=None)]
    rows = thread_rows(steps)
    assert len({row["thread_id"] for row in rows.values()}) == 1
    assert all("namespace_incomplete" in row["reasons"] for row in rows.values())
    assert all(ref["namespace"] is None for row in rows.values() for ref in row["native_refs"])


def test_missing_identity_gets_stable_single_step_address_not_inferred_thread(thread_rows):
    first = make_step(1, response=reply("one"))
    second = make_step(2, messages=[{"role": "user", "content": "hello"},
        {"role": "assistant", "content": [{"type": "text", "text": "one"}]},
        {"role": "user", "content": "again"}])
    rows = thread_rows([first, second])
    assert len({row["thread_id"] for row in rows.values()}) == 2
    assert all(row["identity_state"] == "unresolved" for row in rows.values())
    assert all(row["native_refs"] == [] for row in rows.values())
    assert rows[first.step_id]["thread_id"] == thread_rows([first])[first.step_id]["thread_id"]


def test_conflicting_native_ids_are_retained_without_merge(thread_rows):
    first = make_step(1, client="claude_code", version="2.1.296",
        headers=cc_headers("s", "a") + (("x-claude-code-agent-id", "b"),))
    second = claude(2, actor="a", session="s")
    rows = thread_rows([first, second])
    conflict = rows[first.step_id]
    assert conflict["identity_state"] == "unresolved"
    assert "conflicting_identity" in conflict["reasons"]
    assert {ref["value"] for ref in conflict["native_refs"] if ref["type"] == "actor"} == {"a", "b"}
    assert conflict["thread_id"] != rows[second.step_id]["thread_id"]


def test_opencode_session_executor_alias_and_known_ancestors(thread_rows):
    root, child, grandchild = opencode(1, "root"), opencode(2, "child", "root"), opencode(3, "grand", "child")
    rows = thread_rows([grandchild, root, child])
    a, b, c = (rows[s.step_id] for s in (root, child, grandchild))
    assert all(row["identity_state"] == "reported" for row in (a, b, c))
    assert b["parent_thread_ids"] == [a["thread_id"]]
    assert c["parent_thread_ids"] == [b["thread_id"]]
    assert c["ancestor_thread_ids"] == sorted([a["thread_id"], b["thread_id"]])
    assert a["ancestor_thread_ids"] == []
    assert {ref["type"] for ref in b["native_refs"]} == {"session", "actor"}
    assert {ref["value"] for ref in b["native_refs"]} == {"child"}
    relation, = c["relations"]
    assert relation["resolution_state"] == relation["state"] == "accepted"
    assert relation["from_thread_id"] == b["thread_id"]
    assert relation["to_thread_id"] == c["thread_id"]
    assert relation["evidence"][0]["source_refs"]


def oc_261(n, native, parent=None, extra=()):
    # In two parallel task runs both routing fields stayed at root. Only
    # x-opencode-session-id matched all three CLI session identifiers.
    headers = [("x-opencode-session", "root"), ("x-session-id", "root")]
    if native:
        headers.append(("x-opencode-session-id", native))
    if parent:
        headers.extend([("x-parent-session-id", parent), ("x-opencode-parent-session-id", parent)])
    return make_step(n, protocol="chat", client="opencode", version="2.6.1", headers=headers+list(extra))


def test_opencode_261_session_headers_separate_siblings_without_guessing_triggers(thread_rows):
    steps = [oc_261(1, "root"), oc_261(2, "a", "root"), oc_261(3, "b", "root"),
             oc_261(4, "b", "root"), oc_261(5, "a", "root"), oc_261(6, "root")]
    rows = thread_rows(steps)
    root, a, b = [rows[s.step_id] for s in steps[:3]]
    assert len({r["thread_id"] for r in rows.values()}) == 3
    assert [rows[s.step_id]["thread_id"] for s in steps[3:]] == [r["thread_id"] for r in (b, a, root)]
    assert root["parent_thread_ids"] == []
    for child, native in [(a, "a"), (b, "b")]:
        assert child["identity_state"] == "reported"
        assert {v["value"] for v in child["native_refs"]} == {native}
        assert {r["name"] for v in child["native_refs"] for r in v["source_refs"]} == {"x-opencode-session-id"}
        assert child["parent_thread_ids"] == [root["thread_id"]]
        assert [r["type"] for r in child["relations"]] == ["parent_session"]
        assert "thread_trigger_not_recorded" in child["reasons"]


def test_opencode_261_conflicting_or_missing_native_evidence_does_not_merge(thread_rows):
    steps = [oc_261(1, "root"), oc_261(2, "a", "root", (("x-opencode-session-id", "b"),)),
             oc_261(3, None, "root"), oc_261(4, "a", "root", (("x-parent-session-id", "b"),)),
             oc_261(5, "b", "b"), replace(oc_261(6, "c", "root"), client_version="future")]
    rows = thread_rows(steps)
    root, conflict, missing, parents, self_parent, future = [rows[s.step_id] for s in steps]
    assert conflict["identity_state"] == missing["identity_state"] == "unresolved"
    assert len({v["thread_id"] for v in (root, conflict, missing)}) == 3
    assert all(r["parent_thread_ids"] == [] for r in (parents, self_parent))
    assert future["parent_thread_ids"] == [root["thread_id"]]
    assert {v["value"] for v in future["native_refs"]} == {"c"}


def test_claude_334_subagent_and_direct_parent_are_separate_evidence(thread_rows):
    def step(n, actor=None, parent=None):
        headers = cc_headers("main", actor)
        if parent:
            headers += (("x-claude-code-parent-agent-id", parent),)
        return make_step(n, client="claude_code", version="2.1.334", headers=headers)
    steps = [step(1), step(2, "a"), step(3, "b"), step(4, "c", "a"), step(5, "a"), step(6)]
    rows = thread_rows(steps)
    root, a, b, c, again, last = [rows[s.step_id] for s in steps]
    assert root["thread_id"] == last["thread_id"] and a["thread_id"] == again["thread_id"]
    assert len({row["thread_id"] for row in rows.values()}) == 4
    assert not a["parent_thread_ids"] and not b["parent_thread_ids"]
    assert c["parent_thread_ids"] == [a["thread_id"]]
    assert all("thread_trigger_not_recorded" in row["reasons"] for row in (a, b, c))
    assert "thread_trigger_not_recorded" not in root["reasons"]


def test_missing_parent_and_unversioned_parent_do_not_become_ancestry(thread_rows):
    missing = opencode(1, "child", "not-recorded")
    unversioned = replace(opencode(2, "other", "child"), client_version=None)
    rows = thread_rows([missing, unversioned])
    assert all(row["ancestor_thread_ids"] == row["parent_thread_ids"] == [] for row in rows.values())
    assert "thread_relation_source_missing" in rows[missing.step_id]["reasons"]
    assert "thread_relation_candidate" in rows[unversioned.step_id]["reasons"]


def test_parent_cycle_does_not_expose_descendants_or_self_ancestry(thread_rows):
    first, second = opencode(1, "a", "b"), opencode(2, "b", "a")
    rows = thread_rows([first, second])
    assert all(row["parent_thread_ids"] == row["ancestor_thread_ids"] == [] for row in rows.values())
    assert all("thread_relation_conflict" in row["reasons"] for row in rows.values())


def test_missing_ancestor_is_visible_beyond_the_direct_parent(thread_rows):
    parent, child = opencode(1, "parent", "not-recorded"), opencode(2, "child", "parent")
    rows = thread_rows([parent, child])
    assert rows[child.step_id]["ancestor_thread_ids"] == [rows[parent.step_id]["thread_id"]]
    assert "ancestor_relations_incomplete" in rows[child.step_id]["reasons"]


def test_reused_actor_across_sessions_does_not_choose_arbitrary_parent(thread_rows):
    first, second = claude(1, actor="parent", session="one"), claude(2, actor="parent", session="two")
    child = make_step(3, client="claude_code", version="2.1.296",
        headers=cc_headers("two", "child") + (("x-claude-code-parent-agent-id", "parent"),))
    rows = thread_rows([first, second, child])
    assert rows[child.step_id]["parent_thread_ids"] == []
    assert "thread_relation_ambiguous" in rows[child.step_id]["reasons"]


def test_accepted_trigger_links_call_owner_to_child_thread(thread_rows):
    call = {"type": "tool_use", "id": "spawn", "name": "subagent", "input": {"task": "fixture"}}
    parent = make_step(1, client="opencode", version="2.0.15", headers=(("x-opencode-session", "root"),),
        response=reply("") | {"content": [call], "stop_reason": "tool_use"})
    child = opencode(2, "child", "root")
    result = make_step(3, client="opencode", version="2.0.15", headers=(("x-opencode-session", "root"),),
        messages=[{"role": "user", "content": "hello"}, {"role": "assistant", "content": [call]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "spawn",
                "content": '{"sessionID":"child"}'}]}])
    rows = thread_rows([parent, child, result])
    target = rows[child.step_id]
    assert target["parent_thread_ids"] == [rows[parent.step_id]["thread_id"]]
    assert "thread_trigger_not_recorded" not in target["reasons"]
    assert {r["type"] for r in target["relations"]} == {"parent_session", "trigger"}
    assert all(r["resolution_state"] == "accepted" for r in target["relations"])


def test_alias_projection_cycle_is_checked_after_typed_relations():
    from ccwa.timeline.signals import extract
    steps = [opencode(1, "a"), opencode(2, "b")]
    original = rebuild(steps)
    a, b = (original.memberships[s.step_id] for s in steps)
    edges = (Relation("session-edge", "parent_session", ObjectRef("session", a.session_id),
                     ObjectRef("session", b.session_id), "reported", (Evidence("synthetic"),)),
             Relation("actor-edge", "parent_executor", ObjectRef("executor", b.actor_id),
                     ObjectRef("executor", a.actor_id), "reported", (Evidence("synthetic"),)))
    reader = reader_for(steps)
    rows = build_threads(steps, original.memberships, {s.step_id: extract(s, reader) for s in steps},
                         edges, (), original.classifications)
    assert all(row["parent_thread_ids"] == row["ancestor_thread_ids"] == [] for row in rows.values())
    assert all({r["resolution_state"] for r in row["relations"]} == {"conflict"} for row in rows.values())
