# feature_ids: SEQ-02, SEQ-03
"""Graph data without pixels; ambiguous, missing and cyclic edges stay visible."""
from dataclasses import replace

from ccwa.protocol.types import freeze, to_dict
from ccwa.timeline.types import identity


def chronological(steps, memberships):
    from ccwa.timeline.types import Relation, ObjectRef, Evidence
    lanes = {}
    for step in sorted(steps, key=lambda s: s.order()):
        member = memberships[step.step_id]
        key = member.actor_id or member.session_id
        if key:
            lanes.setdefault(key, []).append(step)
    output = []
    for entries in lanes.values():
        for first, second in zip(entries, entries[1:]):
            # Cross-run display order is not a precise chronological observation.
            a, b = first.started, second.started
            if not a or not b or a.run_id != b.run_id or a.mono_ns is None or b.mono_ns is None or a.mono_ns > b.mono_ns:
                continue
            output.append(Relation(identity("relation", "chronological", first.step_id, second.step_id), "chronological",
                          ObjectRef("step", first.step_id), ObjectRef("step", second.step_id), "reported",
                          (Evidence("same_run_start_order", compared_refs=(a, b), explanation_key="relation.order_not_causality"),)))
    return tuple(output)


def check_relations(relations):
    adjacency, reverse = {}, {}
    for relation in relations:
        if relation.state != "accepted" or relation.type == "chronological":
            continue
        source = (relation.from_ref.type, relation.from_ref.id)
        target = (relation.to_ref.type, relation.to_ref.id)
        adjacency.setdefault(source, set()).add(target)
        reverse.setdefault(target, set()).add(source)
    # Iterative strongly-connected components avoid a traversal per edge and
    # recursion limits on long, perfectly valid communication chains.
    seen, order = set(), []
    for root in adjacency.keys() | reverse.keys():
        stack = [(root, False)]
        while stack:
            node, closing = stack.pop()
            if closing:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((child, False) for child in adjacency.get(node, ()))
    component = {}
    for root in reversed(order):
        if root in component:
            continue
        stack = [root]
        while stack:
            node = stack.pop()
            if node not in component:
                component[node] = root
                stack.extend(reverse.get(node, ()))

    output = []
    for relation in relations:
        source = (relation.from_ref.type, relation.from_ref.id)
        target = (relation.to_ref.type, relation.to_ref.id)
        if relation.state == "accepted" and relation.type != "chronological" and component.get(source) == component.get(target):
            relation = replace(relation, state="conflict")
        output.append(relation)
    return tuple(output)


def project(steps, memberships, classifications, relations, turns, retries, *, visible_step_ids=None):
    selected = {step.step_id for step in steps} if visible_step_ids is None else set(visible_step_ids)
    lanes, nodes = {}, []
    turns_by_step = {sid: turn.turn_id for turn in turns for sid in turn.step_ids}
    for step in sorted(steps, key=lambda s: s.order()):
        if step.step_id not in selected:
            continue
        member = memberships[step.step_id]
        lane_id = member.actor_id or member.session_id or identity("lane", step.step_id)
        lanes[lane_id] = {"lane_id": lane_id, "session_id": member.session_id, "actor_id": member.actor_id,
                          "label_ref": member.client_session_id or step.step_id,
                          "identity_state": "reported_actor" if member.actor_id else "actor_unknown" if member.session_id else "unresolved"}
        nodes.append({"step_id": step.step_id, "lane_id": lane_id, "turn_id": turns_by_step.get(step.step_id),
                      "started_at": to_dict(step.started), "ended_at": to_dict(step.ended),
                      "kind": classifications[step.step_id].kind, "status": step.status,
                      "timing_ref": step.step_id, "clock_discontinuity": step.clock_discontinuity})
    external, edges = {}, []
    visible_objects = selected | set(lanes)
    visible_objects.update(lane["session_id"] for lane in lanes.values() if lane["session_id"])
    for relation in relations:
        if relation.from_ref.id not in visible_objects and relation.to_ref.id not in visible_objects:
            continue
        for ref in (relation.from_ref, relation.to_ref):
            if ref.id not in visible_objects:
                external[(ref.type, ref.id)] = {"object_ref": to_dict(ref), "locate": {"type": ref.type, "id": ref.id}}
        edge = to_dict(relation)
        edge["default_visible"] = relation.state == "accepted"
        edges.append(edge)
    statuses = {step.step_id: step.status for step in steps}
    groups = []
    for item, kind, group_id in [(t, "turn", t.turn_id) for t in turns] + [(r, "retry", identity("retry", list(r.step_ids))) for r in retries]:
        members = [sid for sid in item.step_ids if sid in selected]
        if members:
            groups.append({"group_id": group_id, "type": kind, "step_ids": members,
                           "summary": {"step_count": len(item.step_ids), "errors": sum(statuses[sid] not in {"ok", "pending", "unknown"} for sid in item.step_ids),
                                       "uncertain": sum(memberships[sid].confidence != "reported" for sid in item.step_ids)}})
    return freeze({"lanes": tuple(lanes.values()), "nodes": nodes, "edges": edges, "groups": groups,
                   "external_refs": tuple(external.values()), "coverage": {"total_steps": len(steps), "shown_steps": len(nodes)}})
