# feature_ids: SEQ-01, SEQ-02, NFR-09
"""History candidate lookup and graph components over an injected work index."""
from dataclasses import replace

from ccwa.timeline.content import sequence, fingerprint, MissingContent
from ccwa.timeline.context import prefix_digests, _new_parts, _relation
from ccwa.timeline.identity import assign, namespace
from ccwa.timeline.signals import extract
from ccwa.timeline.kinds import classify
from ccwa.timeline.types import (StepHeader, ContextBudget, ContextCandidates, RequestClassification,
    RULE_VERSION, Relation, ObjectRef, Evidence, identity)


def scope(step):
    return (step.source_id, step.identity_scope, step.upstream_scope)


def prepare(work, reader):
    has_tool_parts = False
    for ordinal, step in enumerate(work.steps()):
        if not has_tool_parts and any(p.kind in ("tool_call", "tool_result") for p in step.parsed.parts):
            has_tool_parts = True
        work.put("order", step.step_id, ordinal)
        header = StepHeader(step.step_id, step.source_id, step.client, step.client_version,
            step.identity_scope, step.started)
        work.link("headers", "", step.step_id, header, ordinal)
        try:
            signals = extract(step, reader)
        except MissingContent:
            signals = ()
            work.put("missing", step.step_id, True)
        member = assign(step, signals)
        work.put("signals", step.step_id, signals)
        work.put("members", step.step_id, member)
        for kind, value in (("session", member.session_id), ("actor", member.actor_id)):
            if value:
                work.put("identities", (kind, value), True)
        if member.actor_id:
            work.link("actors", member.session_id, member.actor_id, member.actor_id)
        for rid in step.parsed.response.response_ids:
            work.link("response", scope(step)+(rid,), step.step_id, step.step_id, ordinal)
        request = sequence(step.parsed, "request", reader, content=False)
        for index in range(len(step.parsed.response.candidates)):
            response = sequence(step.parsed, "response", reader, content=False, candidate=index)
            if not response:
                continue
            full = request+response
            work.link("prefix", scope(step)+(step.parsed.protocol, len(full), fingerprint(full)),
                (step.step_id, f"{index:020d}"), (step.step_id, index), ordinal)
    return has_tool_parts


def predecessors(work, step, reader, budget=ContextBudget(), *, adjacent=None, ordinal=None):
    sid = step.step_id
    previous = next((p for p in step.parsed.request.server_history_refs if p.path == "/previous_response_id"), None)
    if previous and isinstance(previous.value, str):
        if step.upstream_scope in {"", "unknown"}:
            return ContextCandidates(sid, (), (), (), "upstream_namespace_missing", 0, 0, 0)
        group = scope(step)+(previous.value,)
        count = work.count("response", group)-int(previous.value in step.parsed.response.response_ids)
        matches = []
        for prior in work.linked("response", group):
            if prior != sid:
                matches.append(prior)
                if len(matches) > budget.candidates:
                    break
        ids = tuple(sorted(matches[:budget.candidates]))
        if len(matches) > budget.candidates:
            edges = tuple(_relation(step, p, "reported", "candidate", (previous.source_ref,), ids) for p in ids)
            return ContextCandidates(sid, ids, edges, (), "candidate_budget_exceeded", len(ids), max(1, count-len(ids)), 0)
        if len(ids) == 1:
            return ContextCandidates(sid, ids, (_relation(step, ids[0], "reported", refs=(previous.source_ref,)),),
                _new_parts(step, 0), None, 1, 0, 0)
        if ids:
            return ContextCandidates(sid, ids, tuple(_relation(step, p, "reported", "candidate", (previous.source_ref,), ids) for p in ids),
                (), "ambiguous_response_id", len(ids), 0, 0)
        return ContextCandidates(sid, (), (_relation(step, "response:"+previous.value, "reported", "source_missing", (previous.source_ref,)),),
            (), "server_history_not_recorded", 0, 0, 0)
    request_hash = sequence(step.parsed, "request", reader, content=False)
    # Only one request's prefix digests are retained; matching histories stay on disk.
    digests = tuple(prefix_digests(request_hash))
    request = None
    count, examined, matches, remaining, exhausted = 0, 0, [], 0, False
    for offset in range(len(digests)-1, -1, -1):
        size = offset+1
        if matches and size < matches[0][1]:
            break
        group = scope(step)+(step.parsed.protocol, size, digests[offset])
        # Both passes use the same frozen step order, including clock ties.
        for prior_id, candidate in work.linked("prefix", group, before=ordinal):
            # The prefix index determines candidates. Adjacency is not evidence.
            prior = adjacent if adjacent is not None and adjacent.step_id == prior_id else work.step(prior_id)
            if prior_id == sid or prior.order() >= step.order() or prior.parsed.request.model != step.parsed.request.model:
                continue
            need = sum(ref.utf8_bytes for obj in (step, prior) for part in obj.parsed.parts
                for ref in part.payload.values() if hasattr(ref, "utf8_bytes"))
            if exhausted or examined >= budget.candidates or count+need > budget.text_bytes:
                exhausted = True
                remaining += 1
                continue
            count += need
            examined += 1
            if request is None:
                request = sequence(step.parsed, "request", reader)
            actual = sequence(prior.parsed, "request", reader)+sequence(prior.parsed, "response", reader, candidate=candidate)
            if request[:size] == actual:
                matches.append((prior_id, size))
    ids = tuple(dict.fromkeys(p for p, _ in matches))
    if remaining:
        return ContextCandidates(sid, ids, tuple(_relation(step, p, state="candidate", alternatives=ids) for p in ids),
            (), "candidate_budget_exceeded", examined, remaining, count)
    if len(ids) == 1:
        return ContextCandidates(sid, ids, (_relation(step, ids[0]),), _new_parts(step, matches[0][1]), None, examined, 0, count)
    if ids:
        return ContextCandidates(sid, ids, tuple(_relation(step, p, state="candidate", alternatives=ids) for p in ids),
            (), "ambiguous_history", examined, 0, count)
    initial = len(request_hash) == 1 and request_hash[0]["role"] == "user" and bool(_new_parts(step, 0))
    return ContextCandidates(sid, (), (), _new_parts(step, 0) if initial else (), "initial_input" if initial else "context_break", examined, 0, count)


def contexts(work, reader):
    adjacent = None
    for ordinal, step in enumerate(work.steps()):
        sid, signals = step.step_id, work.get("signals", step.step_id)
        try:
            if work.has("missing", sid):
                raise MissingContent(sid)
            context = predecessors(work, step, reader, adjacent=adjacent, ordinal=ordinal)
            classification = classify(step, signals, context, reader)
        except MissingContent:
            context = ContextCandidates(sid, (), (), (), "content_unavailable", 0, 0, 0)
            classification = RequestClassification("other", None, "content_unavailable", RULE_VERSION, "unresolved", (), reason="content_unavailable")
        adjacent = step
        work.put("contexts", sid, context)
        work.put("classes", sid, classification)
        for relation in context.relations:
            work.put("relations", relation.relation_id, relation)
        member = work.get("members", sid)
        for signal in signals:
            if signal.type not in {"parent_session", "parent_executor"}:
                continue
            kind = "session" if signal.type == "parent_session" else "actor"
            target = member.session_id if kind == "session" else member.actor_id
            if not target:
                continue
            parent = identity(kind, *namespace(step), signal.value)
            state = "accepted" if work.has("identities", (kind, parent)) and signal.confidence == "reported" else "candidate" if signal.confidence != "reported" else "source_missing"
            target_type = "session" if kind == "session" else "executor"
            evidence = Evidence("reported_"+signal.type, (signal.source_ref,), explanation_key="relation.reported_parent")
            relation = Relation(identity("relation", signal.type, parent, target), signal.type,
                ObjectRef(target_type, parent), ObjectRef(target_type, target), signal.confidence, (evidence,), state=state)
            work.put("relations", relation.relation_id, relation)


def check_relations(work):
    """Kosaraju's two passes with disk stacks, adjacency and finish order."""
    for relation in work.values("relations"):
        if relation.state != "accepted" or relation.type == "chronological":
            continue
        a, b = (relation.from_ref.type, relation.from_ref.id), (relation.to_ref.type, relation.to_ref.id)
        work.put("vertices", a, a)
        work.put("vertices", b, b)
        work.link("adjacency", a, b, b)
        work.link("reverse", b, a, a)
    for root in work.values("vertices"):
        if work.has("seen", root):
            continue
        work.push("dfs", (root, False))
        while (entry := work.pop("dfs")) is not None:
            node, closing = entry
            if closing:
                work.push("finish", node)
            elif not work.has("seen", node):
                work.put("seen", node, True)
                work.push("dfs", (node, True))
                for child in work.linked("adjacency", node):
                    if not work.has("seen", child):
                        work.push("dfs", (child, False))
    while (root := work.pop("finish")) is not None:
        if work.has("component", root):
            continue
        work.push("dfs", root)
        while (node := work.pop("dfs")) is not None:
            if not work.has("component", node):
                work.put("component", node, root)
                for child in work.linked("reverse", node):
                    if not work.has("component", child):
                        work.push("dfs", child)
    for rid, relation in work.items("relations"):
        a, b = (relation.from_ref.type, relation.from_ref.id), (relation.to_ref.type, relation.to_ref.id)
        if relation.state == "accepted" and relation.type != "chronological" and work.get("component", a) == work.get("component", b):
            relation = replace(relation, state="conflict")
            work.put("relations", rid, relation)
            if relation.type == "context" and work.has("contexts", relation.to_ref.id):
                context = work.get("contexts", relation.to_ref.id)
                work.put("contexts", relation.to_ref.id, replace(context, reason="relation_conflict", new_input_part_ids=()))
        if relation.type == "parent_session" and relation.state == "accepted":
            work.put("parent_pairs", (relation.from_ref.id, relation.to_ref.id), True)


def candidates(work):
    def group(sid):
        while (parent := work.get("unions", sid)) is not None:
            sid = parent
        return sid
    for relation in work.values("relations"):
        if relation.type == "context" and relation.state == "accepted":
            a, b = relation.from_ref.id, relation.to_ref.id
            ma, mb = work.get("members", a), work.get("members", b)
            if ma and mb and not ma.session_id and not mb.session_id:
                ga, gb = group(a), group(b)
                if ga != gb:
                    work.put("unions", max(ga, gb), min(ga, gb))
                    work.put("connected", ga, True)
                    work.put("connected", gb, True)
    for sid, member in work.items("members"):
        if not member.session_id and work.has("connected", sid):
            work.put("members", sid, replace(member, candidate_group_id=identity("candidate", group(sid)), confidence="inferred"))
