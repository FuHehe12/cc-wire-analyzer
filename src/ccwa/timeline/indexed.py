# feature_ids: SEQ-01, SEQ-02, SEQ-03, SEQ-04
"""Bounded working-set rebuild; domain rules depend on an injected row index."""
from dataclasses import replace

from ccwa.protocol.types import to_dict
from ccwa.timeline import indexed_context, indexed_turns, indexed_tools, threads_indexed
from ccwa.timeline.timing import measure
from ccwa.timeline.types import Relation, Evidence, ObjectRef, identity


def rebuild(work, reader):
    has_tool_parts = work.phase("prepare", lambda: indexed_context.prepare(work, reader))
    work.phase("contexts", lambda: indexed_context.contexts(work, reader))
    work.phase("relations", lambda: indexed_context.check_relations(work))
    work.phase("candidates", lambda: indexed_context.candidates(work))
    work.phase("ancestry", lambda: indexed_turns.index_ancestry(work))
    # Older checkpoints lack the hint. Only a confirmed absence can avoid this scan.
    work.phase("pair", lambda: None if has_tool_parts is False else indexed_tools.pair(work, reader))
    work.phase("turns", lambda: indexed_turns.build(work, reader))
    work.phase("triggers", lambda: indexed_tools.triggers(work, reader))
    work.phase("threads", lambda: threads_indexed.rebuild(work, work.linked("headers", "")))
    work.phase("chronological", lambda: chronological(work))
    work.phase("edges", lambda: edges(work))


def edges(work):
    for relation in work.values("relations"):
        edge = to_dict(relation) | {"default_visible": relation.state == "accepted"}
        for target in {relation.from_ref.id, relation.to_ref.id}:
            work.link("edges", target, relation.relation_id, edge)


def chronological(work):
    for step in work.linked("headers", ""):
        member = work.get("members", step.step_id)
        lane = member.actor_id or member.session_id
        if not lane:
            continue
        prior = work.get("last_lane", lane)
        if prior:
            sid, a = prior
            b = step.started
            if a and b and a.run_id == b.run_id and a.mono_ns is not None and b.mono_ns is not None and a.mono_ns <= b.mono_ns:
                relation = Relation(identity("relation", "chronological", sid, step.step_id), "chronological",
                    ObjectRef("step", sid), ObjectRef("step", step.step_id), "reported",
                    (Evidence("same_run_start_order", compared_refs=(a, b), explanation_key="relation.order_not_causality"),))
                work.put("relations", relation.relation_id, relation)
        work.put("last_lane", lane, (step.step_id, step.started))


def projection(work, step):
    sid = step.step_id
    member, context = work.get("members", sid), work.get("contexts", sid)
    classification = work.get("classes", sid)
    tid = work.get("step_turn", sid)
    turn = work.get("turns", tid) if tid else None
    lane_id = member.actor_id or member.session_id or identity("lane", sid)
    lane = {"lane_id": lane_id, "session_id": member.session_id, "actor_id": member.actor_id,
        "label_ref": member.client_session_id or sid,
        "identity_state": "reported_actor" if member.actor_id else "actor_unknown" if member.session_id else "unresolved"}
    node = {"step_id": sid, "lane_id": lane_id, "turn_id": tid, "started_at": to_dict(step.started),
        "ended_at": to_dict(step.ended), "kind": classification.kind, "status": step.status,
        "timing_ref": sid, "clock_discontinuity": step.clock_discontinuity}
    groups = []
    if turn:
        groups.append({"group_id": tid, "type": "turn", "step_ids": [sid], "summary": work.get("turn_stats", tid)})
    for retry in work.linked("retries", sid):
        stats = {"step_count": len(retry.step_ids), "errors": 0, "uncertain": 0}
        for rid in retry.step_ids:
            stats["errors"] += work.step(rid).status not in {"ok", "pending", "unknown"}
            stats["uncertain"] += work.get("members", rid).confidence != "reported"
        groups.append({"group_id": identity("retry", list(retry.step_ids)), "type": "retry", "step_ids": [sid], "summary": stats})
    edges = {}
    for target in {sid, member.session_id, member.actor_id, *work.linked("step_calls", sid)}:
        if target:
            for edge in work.linked("edges", target):
                edges[edge["relation_id"]] = edge
    return {"step_id": sid, "client": step.client, "membership": to_dict(member),
        "thread": threads_indexed.projection(work, sid),
        "classification": to_dict(classification), "context": to_dict(context), "timing": to_dict(measure(step)),
        "turn": to_dict(replace(turn, step_ids=(sid,))) if turn else None, "turn_ordinal": work.get("turn_ordinal", sid),
        "node": node, "lane": lane, "edges": list(edges.values()), "groups": groups,
        "calls": [to_dict(indexed_tools.completed_call(work, cid)) for cid in work.linked("step_calls", sid)],
        "results": [to_dict(r) for r in work.linked("results", sid)], "history_only": list(work.linked("history_only", sid))}
