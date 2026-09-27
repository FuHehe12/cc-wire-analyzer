# feature_ids: SEQ-01, SEQ-02
"""Membership and parent relations use separate, source-scoped identities."""
from ccwa.timeline.types import Membership, Evidence, ObjectRef, Relation, identity


def namespace(step):
    return (step.source_id, step.client, step.identity_scope or "namespace_incomplete")


def assign(step, signals):
    groups = {name: [s for s in signals if s.type == name and s.confidence == "reported"] for name in ("session", "actor")}
    sessions, actors = {s.value for s in groups["session"]}, {s.value for s in groups["actor"]}
    evidence = tuple(Evidence("reported_" + s.type, (s.source_ref,), explanation_key="identity.reported") for s in signals)
    if len(sessions) > 1 or len(actors) > 1:
        return Membership(None, None, None, "unresolved", evidence, reasons=("conflicting_identity",))
    session = next(iter(sessions), None)
    actor = next(iter(actors), None)
    reasons = ("namespace_incomplete",) if step.identity_scope is None else ()
    return Membership(identity("session", *namespace(step), session) if session else None,
                      session, identity("actor", *namespace(step), actor) if actor else None,
                      "reported" if session or actor else "unresolved", evidence, reasons=reasons)


def parent_relations(step, signals, members):
    member = members[step.step_id]
    out = []
    for signal in signals:
        if signal.type not in {"parent_session", "parent_executor"}:
            continue
        parent_kind = "session" if signal.type == "parent_session" else "actor"
        target_id = member.session_id if parent_kind == "session" else member.actor_id
        if target_id is None:
            continue
        parent_id = identity(parent_kind, *namespace(step), signal.value)
        evidence = Evidence("reported_" + signal.type, (signal.source_ref,), explanation_key="relation.reported_parent")
        target_type = "session" if parent_kind == "session" else "executor"
        present = any((m.session_id if parent_kind == "session" else m.actor_id) == parent_id for m in members.values())
        state = "accepted" if present and signal.confidence == "reported" else "candidate" if signal.confidence != "reported" else "source_missing"
        out.append(Relation(identity("relation", signal.type, parent_id, target_id), signal.type,
                            ObjectRef(target_type, parent_id), ObjectRef(target_type, target_id),
                            signal.confidence, (evidence,), state=state))
    return tuple(out)
