# feature_ids: SEQ-01, SEQ-02
"""Reported turns or unique-branch inferred turns; retries remain separate steps."""
from dataclasses import replace

from ccwa.timeline.content import sequence, parameters, user_parts, fingerprint, read_text
from ccwa.timeline.kinds import origin
from ccwa.timeline.types import Turn, RetryGroup, Evidence, ObjectRef, identity


def request_key(step, reader):
    parsed = step.parsed
    systems = [(read_text(p.payload.get("content"), reader) if p.payload.get("content") else None)
               for p in parsed.parts if p.container_id in parsed.request.instructions]
    tools = [(t.name, t.namespace, read_text(t.description_ref, reader), read_text(t.schema_ref, reader)) for t in parsed.request.tools]
    return {"protocol": parsed.protocol, "model": parsed.request.model, "system": systems, "tools": tools,
            "parameters": parameters(parsed, reader), "history": sequence(parsed, "request", reader)}


def build_turns(steps, memberships, contexts, signals, reader):
    turns, step_turn, retries = [], {}, []
    request_index = {}
    by_id = {s.step_id: s for s in steps}
    for step in sorted(steps, key=lambda s: s.order()):
        sid, member, context = step.step_id, memberships[step.step_id], contexts[step.step_id]
        scoped = (step.source_id, step.identity_scope, member.actor_id or member.session_id or sid)
        key = request_key(step, reader)
        digest = fingerprint(key)
        previous = request_index.get(scoped + (digest,), [])
        matching = [p for p in previous if (p.status not in {"ok"} or p.ended is None) and request_key(p, reader) == key]
        # A repeated failure on the same known branch is one retry chain. Several
        # independent turn candidates remain ambiguous rather than nearest-wins.
        groups = {step_turn[p.step_id] for p in matching if p.step_id in step_turn}
        if len(matching) > 1 and len(groups) == 1 and all(p.step_id in step_turn for p in matching):
            matching = [max(matching, key=lambda p: p.order())]
        if len(matching) == 1 and matching[0].step_id in step_turn:
            prior_id = matching[0].step_id
            ti = step_turn[prior_id]
            turns[ti] = replace(turns[ti], step_ids=turns[ti].step_ids + (sid,))
            step_turn[sid] = ti
            retries.append(RetryGroup((prior_id, sid), "inferred", "same_request_after_unfinished_or_failed",
                                     (Evidence("exact_retry", compared_refs=(ObjectRef("step", prior_id), ObjectRef("step", sid))),)))
            request_index.setdefault(scoped + (digest,), []).append(step)
            continue
        request_index.setdefault(scoped + (digest,), []).append(step)
        reported = {s.value for s in signals[sid] if s.type in {"turn", "input"} and s.confidence == "reported"}
        if len(reported) == 1:
            turn_id = identity("turn", *scoped, next(iter(reported)))
            existing = next((i for i, t in enumerate(turns) if t.turn_id == turn_id), None)
            if existing is not None:
                turns[existing] = replace(turns[existing], step_ids=turns[existing].step_ids + (sid,))
                step_turn[sid] = existing
                continue
            boundary = "reported"
        else:
            if context.reason not in {None, "initial_input"}:
                continue
            if not context.new_input_part_ids:
                if len(context.predecessors) == 1 and context.predecessors[0] in step_turn:
                    ti = step_turn[context.predecessors[0]]
                    turns[ti] = replace(turns[ti], step_ids=turns[ti].step_ids + (sid,))
                    step_turn[sid] = ti
                continue
            turn_id = identity("turn", step.source_id, sid, list(context.new_input_part_ids))
            boundary = "inferred"
        inputs = user_parts(step.parsed, context.new_input_part_ids)
        who, basis = origin(step, inputs, reader)
        branch = member.actor_id or member.candidate_group_id or identity("branch", sid)
        turns.append(Turn(turn_id, branch, tuple(ObjectRef("part", p.part_id) for p in inputs), who, basis,
                          boundary, (sid,), coverage=("start_inferred",) if boundary == "inferred" else ()))
        step_turn[sid] = len(turns) - 1
    return tuple(turns), tuple(retries)
