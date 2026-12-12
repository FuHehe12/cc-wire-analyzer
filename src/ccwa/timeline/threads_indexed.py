# feature_ids: SEQ-01, SEQ-02, NFR-09
"""Thread relationships over bounded metadata rows; no history materialization."""
from ccwa.protocol.types import to_dict
from ccwa.timeline.threads import RELATION_TYPES, identify, resolve_relation


def rebuild(work, steps=None):
    prepare(work, work.steps() if steps is None else steps)
    relations(work)
    components(work)
    accepted_parents(work)
    ancestors(work)


def prepare(work, steps):
    for step in steps:
        sid = step.step_id
        member, signals = work.get("members", sid), work.get("signals", sid)
        thread = identify(step, member, signals)
        tid = thread["thread_id"]
        work.put("thread_steps", sid, thread)
        work.put("thread_ids", tid, tid)
        work.link("thread_refs", ("step", sid), tid, tid)
        for kind, value in (("session", member.session_id), ("executor", member.actor_id)):
            if value:
                work.link("thread_refs", (kind, value), tid, tid)
        if work.get("classes", sid).kind == "subagent":
            work.put("thread_children", tid, True)
    for call in work.values("calls"):
        thread = work.get("thread_steps", call.step_id)
        if thread:
            tid = thread["thread_id"]
            work.link("thread_refs", ("call", call.tool_call_id), tid, tid)


def relations(work):
    for relation in work.values("relations"):
        if relation.type not in RELATION_TYPES:
            continue
        value = resolve_relation(relation, lambda ref: work.linked("thread_refs", ref))
        rid = relation.relation_id
        work.put("thread_relations", rid, value)
        for ref in (relation.from_ref, relation.to_ref):
            for tid in work.linked("thread_refs", (ref.type, ref.id)):
                work.link("thread_relation_refs", tid, rid, rid)
        if value["resolution_state"] == "accepted":
            parent, child = value["from_thread_id"], value["to_thread_id"]
            work.link("thread_forward", parent, child, child)
            work.link("thread_reverse", child, parent, parent)


def components(work):
    # A projection may alias session and executor endpoints. Check again after
    # aliasing: a cycle absent from the typed source graph can appear here.
    for root in work.values("thread_ids"):
        if work.has("thread_seen", root):
            continue
        work.push("thread_dfs", (root, False))
        while (entry := work.pop("thread_dfs")) is not None:
            node, closing = entry
            if closing:
                work.push("thread_finish", node)
            elif not work.has("thread_seen", node):
                work.put("thread_seen", node, True)
                work.push("thread_dfs", (node, True))
                for child in work.linked("thread_forward", node):
                    if not work.has("thread_seen", child):
                        work.push("thread_dfs", (child, False))
    while (root := work.pop("thread_finish")) is not None:
        if work.has("thread_component", root):
            continue
        work.push("thread_dfs", root)
        while (node := work.pop("thread_dfs")) is not None:
            if not work.has("thread_component", node):
                work.put("thread_component", node, root)
                for parent in work.linked("thread_reverse", node):
                    if not work.has("thread_component", parent):
                        work.push("thread_dfs", parent)


def accepted_parents(work):
    for rid, relation in work.items("thread_relations"):
        parent, child = relation["from_thread_id"], relation["to_thread_id"]
        if relation["resolution_state"] != "accepted":
            continue
        if work.get("thread_component", parent) == work.get("thread_component", child):
            work.put("thread_relations", rid, relation | {"resolution_state": "conflict"})
            continue
        work.link("thread_parents", child, parent, parent)
        if relation["type"] == "trigger":
            work.put("thread_triggered", child, True)
    for tid in work.values("thread_ids"):
        if work.has("thread_children", tid) and next(iter(work.linked("thread_parents", tid)), None) is None:
            work.put("thread_incomplete", tid, True)
        for rid in work.linked("thread_relation_refs", tid):
            relation = work.get("thread_relations", rid)
            if relation["resolution_state"] != "accepted":
                work.put("thread_incomplete", tid, True)


def ancestors(work):
    for root in work.values("thread_ids"):
        for parent in work.linked("thread_parents", root):
            work.push("thread_ancestry", parent)
        while (node := work.pop("thread_ancestry")) is not None:
            if node == root or work.has("thread_ancestor_seen", (root, node)):
                continue
            work.put("thread_ancestor_seen", (root, node), True)
            work.link("thread_ancestors", root, node, node)
            if work.has("thread_incomplete", node):
                work.put("thread_ancestry_incomplete", root, True)
            for parent in work.linked("thread_parents", node):
                work.push("thread_ancestry", parent)


def projection(work, sid):
    base = work.get("thread_steps", sid)
    tid = base["thread_id"]
    parents = sorted(work.linked("thread_parents", tid))
    relations = sorted((work.get("thread_relations", rid)
                        for rid in work.linked("thread_relation_refs", tid)), key=lambda r: r["relation_id"])
    reasons = set(base["reasons"])
    if work.has("thread_ancestry_incomplete", tid):
        reasons.add("ancestor_relations_incomplete")
    for relation in relations:
        state = relation["resolution_state"]
        if state != "accepted":
            reasons.add("thread_relation_" + state)
    if work.has("thread_children", tid):
        if not parents:
            reasons.add("parent_thread_not_recorded")
        if not work.has("thread_triggered", tid):
            reasons.add("thread_trigger_not_recorded")
    return to_dict(base | {"parent_thread_ids": parents,
        "ancestor_thread_ids": sorted(work.linked("thread_ancestors", tid)),
        "relations": relations, "reasons": sorted(reasons)})
