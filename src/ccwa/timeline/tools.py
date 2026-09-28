# feature_ids: SEQ-01, SEQ-02, TOOL-01
"""Pair local call occurrences, not reusable vendor call IDs."""
from dataclasses import replace
from collections import defaultdict

from ccwa.protocol.types import freeze, ContentRef
from ccwa.timeline.content import parts_in
from ccwa.timeline.timing import ready_at
from ccwa.timeline.types import ToolCall, ResultOccurrence, PairingResult, Evidence, ObjectRef, identity


def ancestors(step_id, contexts):
    result, pending = set(), [step_id]
    while pending:
        current = pending.pop()
        ctx = contexts[current]
        if ctx.reason is None and len(ctx.predecessors) == 1:
            parent = ctx.predecessors[0]
            if parent not in result and parent in contexts:
                result.add(parent)
                pending.append(parent)
    result.discard(step_id)
    return result


def ancestry_lookup(contexts):
    children, roots = defaultdict(list), []
    for sid, ctx in contexts.items():
        if ctx.reason is None and len(ctx.predecessors) == 1 and ctx.predecessors[0] in contexts:
            children[ctx.predecessors[0]].append(sid)
        else:
            roots.append(sid)
    spans, seen, clock = {}, set(), 0
    for root in roots + list(contexts):
        stack = [(root, False)]
        while stack:
            sid, closing = stack.pop()
            if closing:
                spans[sid][1] = clock
                clock += 1
            elif sid not in seen:
                seen.add(sid)
                spans[sid] = [clock, None]
                clock += 1
                stack.append((sid, True))
                stack.extend((child, False) for child in children[sid])
    return lambda parent, child: parent != child and spans[parent][0] <= spans[child][0] < spans[parent][1]


def pair(steps, memberships, contexts, reader):
    by_id, calls, results, history = {s.step_id: s for s in steps}, [], [], []
    part_index = {}
    for step in steps:
        candidate_for = {box.container_id: candidate.index for candidate in step.parsed.response.candidates for box in candidate.containers}
        for box, part in parts_in(step.parsed, "response"):
            part_index[part.part_id] = part
            if part.kind == "tool_call" and isinstance(part.payload.get("arguments"), ContentRef):
                cid = identity("call", step.step_id, candidate_for[box.container_id], part.part_id, part.ordinal)
                calls.append(ToolCall(cid, step.step_id, part.part_id, candidate_for[box.container_id], part.ordinal,
                                      part.payload.get("call_id"), part.payload.get("name"), part.payload.get("execution", "unknown"),
                                      part.payload["arguments"], ready_at(step, part), "pending", namespace=part.payload.get("namespace")))
        for direction in ("request", "response"):
            for _, part in parts_in(step.parsed, direction):
                if part.kind == "tool_call" and direction == "request":
                    history.append((step, part))
                if part.kind != "tool_result" or not isinstance(part.payload.get("content"), ContentRef):
                    continue
                content = part.payload["content"]
                results.append((ResultOccurrence(identity("result", step.step_id, part.part_id), step.step_id, part.part_id,
                                                 part.payload.get("call_id"), content, content.content_hash,
                                                 part.payload.get("error_marker", "unknown"), step.started, (), "unmatched"), direction))
    paired_results, occurrences = [], {call.tool_call_id: [] for call in calls}
    calls_by_id, actors = defaultdict(list), defaultdict(set)
    for call in calls:
        source = by_id[call.step_id]
        calls_by_id[source.source_id, source.identity_scope, call.call_id].append(call)
    for member in memberships.values():
        if member.actor_id:
            actors[member.session_id].add(member.actor_id)
    is_ancestor = ancestry_lookup(contexts)
    history_only = []
    for result, direction in results:
        step, member = by_id[result.step_id], memberships[result.step_id]
        prior = lambda sid: is_ancestor(sid, result.step_id)
        candidates = []
        for call in calls_by_id[step.source_id, step.identity_scope, result.call_id]:
            if not result.call_id or call.call_id != result.call_id:
                continue
            source = by_id[call.step_id]
            owner = memberships[call.step_id]
            if source.source_id != step.source_id or source.identity_scope != step.identity_scope:
                continue
            if call.execution == "server":
                if direction == "response" and call.step_id == result.step_id:
                    candidates.append(call)
                continue
            if direction != "request" or source.order() >= step.order():
                continue
            if member.actor_id and owner.actor_id and member.actor_id != owner.actor_id:
                continue
            same_actor = member.actor_id is not None and member.actor_id == owner.actor_id
            same_branch = prior(call.step_id)
            same_session = member.session_id is not None and member.session_id == owner.session_id
            if same_actor or same_branch or same_session:
                candidates.append(call)
        branch = [call for call in candidates if prior(call.step_id)]
        if branch:
            candidates = branch
        ids = tuple(call.tool_call_id for call in candidates)
        state = "paired" if len(ids) == 1 else "ambiguous" if ids else "unmatched"
        if not ids:
            hist = [p for s, p in history if s.step_id == step.step_id and p.payload.get("call_id") == result.call_id and result.call_id]
            if hist:
                state = "history_only"
        # A unique session alone is insufficient if multiple explicit executors
        # exist or a context branch is unresolved, even with one recorded call.
        if len(ids) == 1 and candidates[0].execution != "server":
            owner = memberships[candidates[0].step_id]
            known_actors = actors[member.session_id]
            if not member.actor_id and len(known_actors) > 1 and not prior(candidates[0].step_id):
                state = "ambiguous"
            if contexts[result.step_id].reason in {"ambiguous_history", "candidate_budget_exceeded"} and not prior(candidates[0].step_id) and not (member.actor_id and member.actor_id == owner.actor_id):
                state = "ambiguous"
        updated = replace(result, paired_tool_call_ids=ids if state == "paired" else (), pairing_state=state,
                          candidate_tool_call_ids=ids if state == "ambiguous" else ())
        if state == "paired":
            prior_results = occurrences[ids[0]]
            duplicate = next((r.occurrence_id for r in prior_results if r.content_hash == result.content_hash
                              and r.content_ref.utf8_bytes == result.content_ref.utf8_bytes
                              and reader(r.content_ref) == reader(result.content_ref)), None)
            updated = replace(updated, duplicate_of=duplicate)
            prior_results.append(updated)
        paired_results.append(updated)
    updated_calls = []
    for call in calls:
        matches = occurrences[call.tool_call_id]
        reasons = ("multiple_distinct_results",) if len([r for r in matches if r.duplicate_of is None]) > 1 else ()
        evidence = tuple(Evidence("unique_scoped_call_id", compared_refs=(ObjectRef("call", call.tool_call_id), ObjectRef("part", r.part_id)),
                                  explanation_key="tool.pairing") for r in matches)
        updated_calls.append(replace(call, state="paired" if matches else "pending",
                                     result_occurrences=tuple(r.occurrence_id for r in matches), pairing_evidence=evidence, reasons=reasons))
    for step, part in history:
        owner = memberships[step.step_id]
        possible = [call for call in calls_by_id[step.source_id, step.identity_scope, part.payload.get("call_id")]
                    if call.call_id and by_id[call.step_id].order() < step.order()
                    and (owner.actor_id and memberships[call.step_id].actor_id == owner.actor_id
                         or is_ancestor(call.step_id, step.step_id)
                         or owner.session_id and memberships[call.step_id].session_id == owner.session_id
                         and not (owner.actor_id and memberships[call.step_id].actor_id and owner.actor_id != memberships[call.step_id].actor_id))]
        if not possible:
            history_only.append(freeze({"step_id": step.step_id, "part_id": part.part_id,
                                        "call_id": part.payload.get("call_id"), "name": part.payload.get("name"),
                                        "namespace": part.payload.get("namespace"), "state": "history_only"}))
    return PairingResult(tuple(updated_calls), tuple(paired_results), tuple(history_only))
