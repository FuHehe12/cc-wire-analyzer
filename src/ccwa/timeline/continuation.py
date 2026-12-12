# feature_ids: SEQ-01, SEQ-02
"""Tool evidence may preserve a turn while exact context remains broken."""
import json

from ccwa.timeline.content import parts_in, normalized_part, js_echo
from ccwa.timeline.kinds import is_sidecar
from ccwa.timeline.signals.claude import VERIFIED as CLAUDE
from ccwa.timeline.signals.opencode import VERIFIED as OPENCODE


def matches_echo(source, step, original, echoed, reader):
    expected = normalized_part(original, reader)
    actual = normalized_part(echoed, reader)
    if expected == actual:
        return True
    if (source.client, source.client_version) != (step.client, step.client_version):
        return False
    if not ((step.client in {"claude", "claude_code"} and step.client_version in CLAUDE)
            or (step.client == "opencode" and step.client_version in OPENCODE)):
        return False
    if any("parsed_arguments" not in p.payload or p.payload.get("argument_error") is not None
           for p in (original, echoed)) or "arguments" not in expected:
        return False
    # Only the paired result can keep the turn. Lossy rounding never proves
    # exact history equality, nor may it merge distinct requests on retry.
    expected["arguments"] = json.dumps(js_echo(json.loads(expected["arguments"])), ensure_ascii=False,
                                       sort_keys=True, separators=(",", ":"))
    return expected == actual


def continuation_turn(step, context, reader, results, call_for, step_for, turn_for):
    """Return an existing turn only from exact, unique paired terminal results.

    This neither repairs a context edge nor proves execution. The returned turn
    remains inferred and its original result/call pairing retains source refs.
    Ambiguity, missing calls, cross-turn results and new human/media input stop
    this fallback; a shared session or nearby timestamp alone is insufficient.
    """
    if context.reason != "context_break":
        return None
    groups = []
    for box, part in parts_in(step.parsed, "request"):
        if box.parent_id is not None or box.role in {"system", "developer"}:
            continue
        if not groups or groups[-1][0].container_id != box.container_id:
            groups.append((box, []))
        groups[-1][1].append(part)
    tail = []
    for box, parts in reversed(groups):
        if box.role not in {"user", "tool"}:
            break
        tail.extend(parts)
        if box.role == "user":
            break
    if not tail or any(p.kind != "tool_result" and not (p.kind == "text" and is_sidecar(step, p, reader)) for p in tail):
        return None
    wanted = {p.part_id: p for p in tail if p.kind == "tool_result"}
    by_part = {result.part_id: result for result in results if result.part_id in wanted}
    if not wanted or len(by_part) != len(wanted):
        return None
    history = [part for box, part in parts_in(step.parsed, "request")
               if box.parent_id is None and box.role == "assistant" and part.kind == "tool_call"]
    turns = set()
    for part_id, result in by_part.items():
        if result.pairing_state != "paired" or len(result.paired_tool_call_ids) != 1:
            return None
        call = call_for(result.paired_tool_call_ids[0])
        if call.execution != "client" or not call.call_id:
            return None
        echoes = [part for part in history if part.payload.get("call_id") == call.call_id]
        if len(echoes) != 1:
            return None
        source = step_for(call.step_id)
        if source.order() >= step.order() or source.upstream_scope != step.upstream_scope:
            return None
        original = next((part for part in source.parsed.parts if part.part_id == call.part_id), None)
        if original is None or not matches_echo(source, step, original, echoes[0], reader):
            return None
        turn = turn_for(call.step_id)
        if turn is None:
            return None
        turns.add(turn)
    return next(iter(turns)) if len(turns) == 1 else None


def continuation_coverage(turn):
    return tuple(dict.fromkeys((*turn.coverage, "predecessor_unresolved", "context_break", "tool_result_continuation")))
