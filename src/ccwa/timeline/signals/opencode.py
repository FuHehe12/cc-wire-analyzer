# feature_ids: SEQ-01, SEQ-02
"""OpenCode session headers and structured subagent result triggers."""
from dataclasses import replace
from ccwa.timeline.signals.common import headers


def extract(step, reader):
    # Latest OpenCode uses x-opencode-session-id for actor identity while
    # x-opencode-session / x-session-id route the whole task including children.
    native = list(headers(step, {"x-opencode-session-id": "session",
        "x-opencode-parent-session-id": "parent_session", "x-parent-session-id": "parent_session"}))
    has_v2_header = any(
        s.source_ref and s.source_ref.get("name") in {"x-opencode-session-id", "x-opencode-parent-session-id"}
        for s in native
    )
    if has_v2_header:
        out = native
    else:
        out = list(headers(step, {"x-opencode-session": "session", "x-session-id": "session",
                                  "x-parent-session-id": "parent_session"}))
    if not step.client_version:
        return tuple(replace(s, confidence="unresolved") if s.type == "parent_session" else s for s in out)
    sessions = {s.value for s in out if s.type == "session"}
    parents = {s.value for s in out if s.type == "parent_session"}
    if len(sessions) != 1 or len(parents) > 1 or parents & sessions:
        out = [replace(s, confidence="unresolved") if s.type == "parent_session" else s for s in out]
    return (*out, *(replace(s, type="actor") for s in out if s.type == "session"))


def triggers(steps, pairing, memberships, relations, reader):
    """Only structured sessionID in a paired subagent result is a trigger signal.

    Free text and task descriptions aren't searched. Formats outside this
    explicitly recognized structured shape remain unresolved.
    """
    import json
    from ccwa.timeline.types import Relation, ObjectRef, Evidence, identity
    by_step = {s.step_id: s for s in steps}
    calls = {c.tool_call_id: c for c in pairing.calls}
    parent_pairs = {(r.from_ref.id, r.to_ref.id) for r in relations
                    if r.type == "parent_session" and r.state == "accepted"}
    output, reasons = [], []
    for occurrence in pairing.results:
        result_step = by_step[occurrence.step_id]
        if result_step.client != "opencode" or not result_step.client_version or occurrence.pairing_state != "paired":
            continue
        call = calls[occurrence.paired_tool_call_ids[0]]
        if call.name != "subagent":
            continue
        try:
            value = json.loads(reader(occurrence.content_ref))
        except (ValueError, UnicodeError):
            reasons.append("unrecognized_subagent_result_format")
            continue
        child_id = value.get("sessionID") if isinstance(value, dict) else None
        if not isinstance(child_id, str) or not child_id:
            reasons.append("unrecognized_subagent_result_format")
            continue
        parent_id = memberships[call.step_id].session_id
        candidates = {m.session_id for sid, m in memberships.items() if sid in by_step and m.client_session_id == child_id
                      and by_step[sid].source_id == result_step.source_id
                      and by_step[sid].identity_scope == result_step.identity_scope
                      and (parent_id, m.session_id) in parent_pairs}
        if len(candidates) != 1:
            reasons.append("subagent_trigger_unresolved")
            continue
        child = next(iter(candidates))
        part = next(p for p in result_step.parsed.parts if p.part_id == occurrence.part_id)
        output.append(Relation(identity("relation", "trigger", call.tool_call_id, child), "trigger",
                      ObjectRef("call", call.tool_call_id), ObjectRef("session", child), "reported",
                      (Evidence("opencode_structured_session_result", part.source_refs,
                                (ObjectRef("call", call.tool_call_id),), "relation.tool_trigger"),)))
    return tuple(output), tuple(sorted(set(reasons)))
