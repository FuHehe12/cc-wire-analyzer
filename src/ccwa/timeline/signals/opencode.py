# feature_ids: SEQ-01, SEQ-02
"""Version-specific session headers and separately verified result formats."""
from dataclasses import replace
from ccwa.timeline.signals.common import headers

VERIFIED = frozenset({"2.0.15"})

def extract(step, reader):
    if step.client_version == "2.6.1":
        # x-opencode-session and x-session-id route the whole task, including
        # its children. Only the native session header identifies the actor.
        out = list(headers(step, {"x-opencode-session-id": "session",
            "x-opencode-parent-session-id": "parent_session", "x-parent-session-id": "parent_session"}))
        sessions = {s.value for s in out if s.type == "session"}
        parents = {s.value for s in out if s.type == "parent_session"}
        if len(sessions) != 1 or len(parents) > 1 or parents & sessions:
            out = [replace(s, confidence="unresolved") if s.type == "parent_session" else s for s in out]
    else:
        out = list(headers(step, {"x-opencode-session": "session", "x-session-id": "session",
                                  "x-parent-session-id": "parent_session"}))
        if step.client_version not in VERIFIED:
            return tuple(replace(s, confidence="unresolved") if s.type == "parent_session" else s for s in out)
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
        if result_step.client != "opencode" or result_step.client_version not in VERIFIED or occurrence.pairing_state != "paired":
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
