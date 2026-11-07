# feature_ids: SEQ-01, SEQ-02, SEQ-03, SEQ-04, NFR-09
"""Pure full-scope rebuild. The caller freezes inputs and atomically publishes.

No cache/catalog writes happen here; historical TimelineResult objects are never
mutated. apply_commits returns the invalidation plan for the caller's scheduler.
"""
from dataclasses import replace
from collections import defaultdict

from ccwa.protocol.types import freeze
from ccwa.timeline.content import reader_for, MissingContent
from ccwa.timeline.context import ContextIndex, find_predecessors
from ccwa.timeline.graph import check_relations, project, chronological
from ccwa.timeline.identity import assign, parent_relations, namespace
from ccwa.timeline.kinds import classify
from ccwa.timeline.signals import extract
from ccwa.timeline.timing import measure
from ccwa.timeline.tools import pair
from ccwa.timeline.turns import build_turns
from ccwa.timeline.threads import build as build_threads
from ccwa.timeline.types import (TimelineResult, RULE_VERSION, identity, ContextBudget,
                                 RequestClassification, ContextCandidates, Membership)


def rebuild(steps, *, content_reader=None, budget=None, checkpoint=None):
    steps = tuple(sorted(steps, key=lambda s: s.order()))
    if len({s.step_id for s in steps}) != len(steps):
        raise ValueError("timeline rebuild requires one frozen projection per exchange")
    reader = reader_for(steps, content_reader)
    index = ContextIndex(steps, reader)
    signals, members, contexts, classifications = {}, {}, {}, {}
    relations, reasons = [], []
    for step in steps:
        sid = step.step_id
        try:
            signals[sid] = extract(step, reader)
            members[sid] = assign(step, signals[sid])
            contexts[sid] = find_predecessors(step, index, budget or ContextBudget(), checkpoint)
            relations.extend(contexts[sid].relations)
            classifications[sid] = classify(step, signals[sid], contexts[sid], reader)
        except MissingContent:
            signals.setdefault(sid, ())
            members.setdefault(sid, assign(step, signals[sid]))
            contexts[sid] = ContextCandidates(sid, (), (), (), "content_unavailable", 0, 0, 0)
            classifications[sid] = RequestClassification("other", None, "content_unavailable", RULE_VERSION,
                                                         "unresolved", (), reason="content_unavailable")
        if contexts[sid].reason not in {None, "initial_input"}:
            reasons.append(contexts[sid].reason)
    for step in steps:
        relations.extend(parent_relations(step, signals[step.step_id], members))
    relations = check_relations(tuple({r.relation_id: r for r in relations}.values()))
    # Cycles cannot act as unique predecessors for turn/tool inference.
    for relation in relations:
        if relation.type == "context" and relation.state == "conflict" and relation.to_ref.id in contexts:
            sid = relation.to_ref.id
            contexts[sid] = replace(contexts[sid], reason="relation_conflict", new_input_part_ids=())
    groups = {}

    def group(sid):
        while sid in groups:
            sid = groups[sid]
        return sid

    for relation in relations:
        if relation.type == "context" and relation.state == "accepted":
            a, b = relation.from_ref.id, relation.to_ref.id
            if a in members and b in members and not members[a].session_id and not members[b].session_id:
                ga, gb = group(a), group(b)
                if ga != gb:
                    groups[max(ga, gb)] = min(ga, gb)
    connected = set(groups) | set(groups.values())
    for sid in members:
        if not members[sid].session_id and sid in connected:
            members[sid] = replace(members[sid], candidate_group_id=identity("candidate", group(sid)), confidence="inferred")
    usable = tuple(step for step in steps if contexts[step.step_id].reason != "content_unavailable")
    pairing = pair(usable, members, contexts, reader)
    turns, retries = build_turns(usable, members, contexts, signals, reader, classifications, pairing)
    from ccwa.timeline.signals.opencode import triggers
    trigger_relations, trigger_reasons = triggers(usable, pairing, members, relations, reader)
    reasons.extend(trigger_reasons)
    relations = check_relations(relations + trigger_relations + chronological(steps, members))
    timings = {step.step_id: measure(step) for step in steps}
    session_members = defaultdict(list)
    for step in steps:
        if members[step.step_id].session_id:
            session_members[members[step.step_id].session_id].append(step)
    sessions = []
    for session_id, entries in sorted(session_members.items()):
        first, last = entries[0], entries[-1]
        member = members[first.step_id]
        ids = {s.step_id for s in entries}
        sessions.append(freeze({"session_id": session_id, "source_id": first.source_id, "client": first.client,
                                "client_session_id": member.client_session_id, "namespace": namespace(first),
                                "first_seen_at": first.started, "last_seen_at": last.started,
                                "step_count": len(entries), "turn_count": sum(any(sid in ids for sid in turn.step_ids) for turn in turns),
                                "actors": sorted({members[s.step_id].actor_id for s in entries if members[s.step_id].actor_id}),
                                "membership_state": "reported", "coverage": {"days": sorted({s.day for s in entries}),
                                    "reasons": sorted({r for s in entries for r in members[s.step_id].reasons})}}))
    graph = project(steps, members, classifications, relations, turns, retries)
    threads = build_threads(steps, members, signals, relations, pairing.calls, classifications)
    return TimelineResult(RULE_VERSION, freeze(members), freeze(classifications), freeze(contexts), relations,
                          turns, retries, pairing, freeze(timings), tuple(sessions), graph,
                          freeze({"total_steps": len(steps), "processed_steps": len(steps),
                                  "days": sorted({s.day for s in steps}), "reasons": sorted(set(reasons)),
                                  "reported_memberships": sum(m.confidence == "reported" for m in members.values()),
                                  "unresolved_memberships": sum(m.confidence == "unresolved" for m in members.values()),
                                  "classification_accuracy": None}), freeze(threads))


def apply_commits(changed_step_ids, reverse_dependencies, *, rule_version_changed=False, maximum=1000):
    pending, affected = list(changed_step_ids), set()
    while pending:
        sid = pending.pop()
        if sid in affected:
            continue
        affected.add(sid)
        if len(affected) > maximum or rule_version_changed:
            return freeze({"mode": "rebuild", "affected_steps": tuple(sorted(affected)), "reason": "rule_changed" if rule_version_changed else "affected_budget_exceeded"})
        pending.extend(reverse_dependencies.get(sid, ()))
    return freeze({"mode": "incremental", "affected_steps": tuple(sorted(affected)), "reason": None})
