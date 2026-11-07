# feature_ids: SEQ-01, SEQ-02, NFR-09
"""Stable observed thread identity, independent of timeline rule revisions.

Native sessions and executors are different facts. A session without an
executor is a session scope, never an invented main agent (261107 issue).
"""
from collections import defaultdict
import hashlib
import json

from ccwa.protocol.types import to_dict

RELATION_TYPES = frozenset({"parent_session", "parent_executor", "trigger"})


def stable_id(*values):
    # This version describes the public identity encoding, not parsing rules.
    value = json.dumps(["ccwa-thread-1", *values], ensure_ascii=False,
                       separators=(",", ":"), sort_keys=True)
    return "thread_" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def canonical_client(client):
    return "claude_code" if client == "claude" else client


def native_references(step, signals):
    found = {}
    for signal in signals:
        if signal.type not in {"session", "actor"}:
            continue
        key = (signal.type, signal.value, signal.confidence)
        item = found.setdefault(key, {"type": signal.type, "value": signal.value,
            "client": canonical_client(step.client), "source_id": step.source_id,
            "namespace": step.identity_scope, "confidence": signal.confidence, "source_refs": []})
        ref = to_dict(signal.source_ref)
        if ref is not None and ref not in item["source_refs"]:
            item["source_refs"].append(ref)
    return [found[key] for key in sorted(found)]


def session_actor_alias(signals):
    sessions = [s for s in signals if s.type == "session" and s.confidence == "reported"]
    return any(a.value == s.value and a.source_ref == s.source_ref
               for a in signals if a.type == "actor" and a.confidence == "reported" for s in sessions)


def identify(step, member, signals):
    """Return an address for every step without promoting inferred membership."""
    refs = native_references(step, signals)
    scope = (step.source_id, canonical_client(step.client), step.identity_scope)
    sessions = {s.value for s in signals if s.type == "session" and s.confidence == "reported"}
    actors = {s.value for s in signals if s.type == "actor" and s.confidence == "reported"}
    session = next(iter(sessions)) if len(sessions) == 1 else None
    actor = next(iter(actors)) if len(actors) == 1 else None
    reasons = set(member.reasons)
    if member.confidence == "unresolved" or len(sessions) > 1 or len(actors) > 1:
        tid, state = stable_id(*scope, "step", step.step_id), "unresolved"
        reasons.add("thread_identity_unresolved")
    elif actor and member.actor_id:
        if session_actor_alias(signals):
            tid = stable_id(*scope, "session", session)
        else:
            tid = stable_id(*scope, "actor", session, actor)
        state = "reported"
        if session is None:
            reasons.add("session_identity_missing")
    elif session and member.session_id:
        tid, state = stable_id(*scope, "session", session), "session_scope"
        reasons.add("executor_identity_missing")
    else:
        tid, state = stable_id(*scope, "step", step.step_id), "unresolved"
        reasons.add("thread_identity_unresolved")
    return {"thread_id": tid, "identity_state": state, "native_refs": refs,
            "parent_thread_ids": [], "ancestor_thread_ids": [], "relations": [],
            "reasons": sorted(reasons)}


def resolve_relation(relation, resolve):
    """Keep the original evidence and separately report thread resolution."""
    def unique(ref):
        iterator = iter(resolve((ref.type, ref.id)))
        first = next(iterator, None)
        return first, first is not None and next(iterator, None) is not None
    parent, parent_many = unique(relation.from_ref)
    child, child_many = unique(relation.to_ref)
    if relation.state != "accepted":
        state = relation.state
    elif parent_many or child_many:
        state = "ambiguous"
    elif parent is None or child is None:
        state = "source_missing"
    elif parent == child:
        state = "conflict"
    else:
        state = "accepted"
    return to_dict(relation) | {"from_thread_id": None if parent_many else parent,
        "to_thread_id": None if child_many else child, "resolution_state": state}


def build(steps, members, signals, relations, calls, classifications):
    """The reference engine shares the production rules through a metadata index."""
    from ccwa.timeline.threads_indexed import rebuild, projection

    class MemoryIndex:
        def __init__(self):
            self.objects, self.links, self.stacks = defaultdict(dict), defaultdict(dict), defaultdict(list)

        def put(self, bucket, key, value):
            self.objects[bucket][key] = value

        def get(self, bucket, key, default=None):
            return self.objects[bucket].get(key, default)

        def has(self, bucket, key):
            return key in self.objects[bucket]

        def items(self, bucket):
            return iter(self.objects[bucket].items())

        def values(self, bucket):
            return iter(self.objects[bucket].values())

        def link(self, bucket, group, key, value):
            self.links[bucket, group][key] = value

        def linked(self, bucket, group):
            return iter(self.links[bucket, group].values())

        def push(self, bucket, value):
            self.stacks[bucket].append(value)

        def pop(self, bucket):
            return self.stacks[bucket].pop() if self.stacks[bucket] else None

        def steps(self):
            return iter(steps)

    work = MemoryIndex()
    for sid, member in members.items():
        work.put("members", sid, member)
        work.put("signals", sid, signals[sid])
        work.put("classes", sid, classifications[sid])
    for relation in relations:
        work.put("relations", relation.relation_id, relation)
    for call in calls:
        work.put("calls", call.tool_call_id, call)
    rebuild(work)
    return {step.step_id: projection(work, step.step_id) for step in steps}
