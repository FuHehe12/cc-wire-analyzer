# feature_ids: SEQ-01, SEQ-02, SEQ-03
"""Turns and retry groups retain member rows in the work index, not tuples."""
from dataclasses import replace

from ccwa.timeline.content import fingerprint, user_parts
from ccwa.timeline.kinds import origin
from ccwa.timeline.continuation import continuation_turn, continuation_coverage
from ccwa.timeline.turns import (request_key, retry_scope, turn_inputs, turn_coverage,
                                 turn_identity, accepts_turn_identity)
from ccwa.timeline.types import Turn, RetryGroup, Evidence, ObjectRef, identity


def build(work, reader):
    for step in work.steps():
        sid = step.step_id
        member, context = work.get("members", sid), work.get("contexts", sid)
        if context.reason == "content_unavailable":
            continue
        if work.get("classes", sid).kind in {"count_tokens", "security", "title", "compact", "hook_eval", "notify_eval", "quota_probe"}:
            continue
        scoped = retry_scope(step, member)
        inputs = turn_inputs(step, context, reader)
        # A successful request cannot start a retry chain. Avoid reading
        # its complete history just to probe a scope with no candidates.
        unfinished = step.status != "ok" or step.ended is None
        previous = ()
        if unfinished or work.has("retry_scopes", scoped):
            key = request_key(step, reader)
            digest = fingerprint(key)
            previous = work.linked("retry_requests", scoped+(digest,))
        latest, count, common, same = None, 0, None, True
        for prior_id in previous:
            prior = work.step(prior_id)
            if request_key(prior, reader) != key:
                continue
            turn = work.get("step_turn", prior_id)
            known = work.get("turn_identity", turn, turn_identity(work.get("members", prior_id)))
            if not accepts_turn_identity(known, member):
                continue
            count += 1
            if count == 1:
                common = turn
            if turn is None or turn != common:
                same = False
            latest = prior_id
        if unfinished:
            work.put("retry_scopes", scoped, True)
            work.link("retry_requests", scoped+(digest,), sid, sid, work.get("order", sid))
        if latest and common and (count == 1 or same):
            append(work, common, step)
            retry = RetryGroup((latest, sid), "inferred", "same_request_after_unfinished_or_failed",
                (Evidence("exact_retry", compared_refs=(ObjectRef("step", latest), ObjectRef("step", sid))),))
            group_id = identity("retry", list(retry.step_ids))
            for target in retry.step_ids:
                work.link("retries", target, group_id, retry)
            continue
        reported = {s.value for s in work.get("signals", sid) if s.type in {"turn", "input"} and s.confidence == "reported"}
        if len(reported) == 1:
            tid = identity("turn", *scoped, member.session_id, next(iter(reported)))
            if work.has("turns", tid):
                append(work, tid, step)
                continue
            boundary = "reported"
        else:
            if not inputs:
                if context.reason is None and len(context.predecessors) == 1:
                    prior_turn = work.get("step_turn", context.predecessors[0])
                    if prior_turn:
                        append(work, prior_turn, step)
                else:
                    prior_turn = continuation_turn(step, context, reader, work.linked("results", sid),
                        lambda cid: work.get("calls", cid), work.step, lambda previous: work.get("step_turn", previous))
                    if prior_turn and append(work, prior_turn, step):
                        turn = work.get("turns", prior_turn)
                        work.put("turns", prior_turn, replace(turn, coverage=continuation_coverage(turn)))
                continue
            tid = identity("turn", step.source_id, sid, [p.part_id for p in inputs])
            boundary = "inferred" if context.reason in {None, "initial_input"} else "unresolved"
        who, basis = origin(step, inputs, reader, work.get("signals", sid))
        branch = member.actor_id or member.candidate_group_id or identity("branch", sid)
        turn = Turn(tid, branch, tuple(ObjectRef("part", p.part_id) for p in inputs), who, basis,
            boundary, (), coverage=turn_coverage(context, boundary))
        work.put("turns", tid, turn)
        append(work, tid, step)


def append(work, tid, step):
    sid = step.step_id
    member = work.get("members", sid)
    known = work.get("turn_identity", tid, (None, None))
    # Keep the whole turn's reported constraints: a missing intermediate header
    # must not bridge two explicitly different executors or sessions.
    if not accepts_turn_identity(known, member):
        return False
    work.put("turn_identity", tid, turn_identity(member, known))
    stats = work.get("turn_stats", tid, {"step_count": 0, "errors": 0, "uncertain": 0})
    work.put("step_turn", sid, tid)
    work.put("turn_ordinal", sid, stats["step_count"])
    stats["step_count"] += 1
    stats["errors"] += step.status not in {"ok", "pending", "unknown"}
    stats["uncertain"] += work.get("members", sid).confidence != "reported"
    work.put("turn_stats", tid, stats)
    return True


def ancestor(work, parent, child):
    """DFS interval index makes lookup independent of history length."""
    a, b = work.get("ancestry", parent), work.get("ancestry", child)
    return parent != child and a is not None and b is not None and a[0] <= b[0] < a[1]


def index_ancestry(work):
    for sid, context in work.items("contexts"):
        if context.reason is None and len(context.predecessors) == 1 and work.has("contexts", context.predecessors[0]):
            work.link("children", context.predecessors[0], sid, sid)
        else:
            work.put("ancestry_roots", sid, sid)
    clock = 0
    # Usable context edges are acyclic after SCC rejection. The second pass also
    # assigns isolated/unresolved nodes, matching the pure reference algorithm.
    for bucket in ("ancestry_roots", "contexts"):
        for sid, _ in work.items(bucket):
            if work.has("ancestry", sid):
                continue
            work.push("ancestry_stack", (sid, False))
            while (entry := work.pop("ancestry_stack")) is not None:
                node, closing = entry
                if closing:
                    first = work.get("ancestry", node)[0]
                    work.put("ancestry", node, (first, clock))
                    clock += 1
                elif not work.has("ancestry", node):
                    work.put("ancestry", node, (clock, None))
                    clock += 1
                    work.push("ancestry_stack", (node, True))
                    for child in work.linked("children", node):
                        work.push("ancestry_stack", (child, False))
