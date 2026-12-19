# feature_ids: SEQ-01, SEQ-02
"""Reported turns or unique-branch inferred turns; retries remain separate steps."""
from dataclasses import replace
from collections import defaultdict

from ccwa.timeline.content import sequence, parameters, user_parts, fingerprint, read_text, parts_in
from ccwa.timeline.kinds import origin, is_sidecar
from ccwa.timeline.continuation import continuation_turn, continuation_coverage
from ccwa.timeline.types import Turn, RetryGroup, Evidence, ObjectRef, identity


def request_key(step, reader):
    parsed = step.parsed
    systems = [(read_text(p.payload.get("content"), reader) if p.payload.get("content") else None)
               for p in parsed.parts if p.container_id in parsed.request.instructions]
    tools = [(t.name, t.namespace, read_text(t.description_ref, reader), read_text(t.schema_ref, reader)) for t in parsed.request.tools]
    return {"protocol": parsed.protocol, "model": parsed.request.model, "system": systems, "tools": tools,
            "parameters": parameters(parsed, reader), "history": sequence(parsed, "request", reader)}


def retry_scope(step, member):
    return (step.source_id, step.identity_scope, step.upstream_scope,
            member.actor_id or member.session_id or "unreported")


def turn_identity(member, known=(None, None)):
    """Retain known session and actor independently across incomplete headers."""
    return tuple(old or new for old, new in zip(known, (member.session_id, member.actor_id)))


def accepts_turn_identity(known, member):
    return all(not old or not new or old == new
               for old, new in zip(known, (member.session_id, member.actor_id)))


def turn_inputs(step, context, reader):
    if context.reason in {None, "initial_input"}:
        parts = user_parts(step.parsed, context.new_input_part_ids)
    else:
        # A missing predecessor cannot erase visible human input. The final
        # user container is only a candidate boundary; never reuse all history.
        pairs = [(box, part) for box, part in parts_in(step.parsed, "request")
                 if box.parent_id is None and box.role not in {"system", "developer"}]
        # dsh appends session and skill reminders as separate user messages.
        # Stop at the first real message, including any assistant/tool boundary.
        while (step.client == "dsh" and pairs and pairs[-1][0].role == "user"
               and pairs[-1][1].kind == "text" and is_sidecar(step, pairs[-1][1], reader)):
            pairs.pop()
        last = pairs[-1][0] if pairs else None
        parts = [part for box, part in pairs if last and box.container_id == last.container_id
                 and box.role == "user" and part.kind == "text"]
    return [part for part in parts if not is_sidecar(step, part, reader)]


def turn_coverage(context, boundary):
    if context.reason not in {None, "initial_input"}:
        return ("predecessor_unresolved", context.reason)
    return ("start_inferred",) if boundary == "inferred" else ()


def build_turns(steps, memberships, contexts, signals, reader, classifications, pairing=None):
    turns, step_turn, retries = [], {}, []
    request_index, owners = {}, {}
    by_id = {s.step_id: s for s in steps}
    results = defaultdict(list)
    calls = {call.tool_call_id: call for call in pairing.calls} if pairing else {}
    for result in pairing.results if pairing else ():
        results[result.step_id].append(result)

    def append(index, step):
        member = memberships[step.step_id]
        if not accepts_turn_identity(owners[index], member):
            return False
        turns[index] = replace(turns[index], step_ids=turns[index].step_ids + (step.step_id,))
        step_turn[step.step_id] = index
        owners[index] = turn_identity(member, owners[index])
        return True

    for step in sorted(steps, key=lambda s: s.order()):
        sid, member, context = step.step_id, memberships[step.step_id], contexts[step.step_id]
        if classifications[sid].kind in {"count_tokens", "security", "title", "compact", "hook_eval", "notify_eval", "quota_probe"}:
            continue
        scoped = retry_scope(step, member)
        inputs = turn_inputs(step, context, reader)
        key = request_key(step, reader)
        digest = fingerprint(key)
        previous = request_index.get(scoped + (digest,), [])
        matching = [p for p in previous if (p.status not in {"ok"} or p.ended is None) and request_key(p, reader) == key
                    and accepts_turn_identity(owners.get(step_turn.get(p.step_id), turn_identity(memberships[p.step_id])), member)]
        # A repeated failure on the same known branch is one retry chain. Several
        # independent turn candidates remain ambiguous rather than nearest-wins.
        groups = {step_turn[p.step_id] for p in matching if p.step_id in step_turn}
        if len(matching) > 1 and len(groups) == 1 and all(p.step_id in step_turn for p in matching):
            matching = [max(matching, key=lambda p: p.order())]
        if len(matching) == 1 and matching[0].step_id in step_turn:
            prior_id = matching[0].step_id
            ti = step_turn[prior_id]
            append(ti, step)
            retries.append(RetryGroup((prior_id, sid), "inferred", "same_request_after_unfinished_or_failed",
                                     (Evidence("exact_retry", compared_refs=(ObjectRef("step", prior_id), ObjectRef("step", sid))),)))
            request_index.setdefault(scoped + (digest,), []).append(step)
            continue
        request_index.setdefault(scoped + (digest,), []).append(step)
        reported = {s.value for s in signals[sid] if s.type in {"turn", "input"} and s.confidence == "reported"}
        if len(reported) == 1:
            turn_id = identity("turn", *scoped, member.session_id, next(iter(reported)))
            existing = next((i for i, t in enumerate(turns) if t.turn_id == turn_id), None)
            if existing is not None:
                append(existing, step)
                continue
            boundary = "reported"
        else:
            if not inputs:
                if context.reason is None and len(context.predecessors) == 1 and context.predecessors[0] in step_turn:
                    ti = step_turn[context.predecessors[0]]
                    # Exact context can be copied by another executor/session.
                    # No new input means an unassigned, still queryable step,
                    # not a fabricated turn.
                    append(ti, step)
                else:
                    ti = continuation_turn(step, context, reader, results[sid], calls.get, by_id.get, step_turn.get)
                    if ti is not None and append(ti, step):
                        turns[ti] = replace(turns[ti], coverage=continuation_coverage(turns[ti]))
                continue
            turn_id = identity("turn", step.source_id, sid, [p.part_id for p in inputs])
            boundary = "inferred" if context.reason in {None, "initial_input"} else "unresolved"
        who, basis = origin(step, inputs, reader, signals[sid])
        branch = member.actor_id or member.candidate_group_id or identity("branch", sid)
        turns.append(Turn(turn_id, branch, tuple(ObjectRef("part", p.part_id) for p in inputs), who, basis,
                          boundary, (sid,), coverage=turn_coverage(context, boundary)))
        step_turn[sid] = len(turns) - 1
        owners[step_turn[sid]] = turn_identity(member)
    return tuple(turns), tuple(retries)
