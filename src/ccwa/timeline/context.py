# feature_ids: SEQ-01, SEQ-02
"""Exact typed history matching. Hashes prune candidates, never prove equality."""
from collections import defaultdict
import hashlib
import json

from ccwa.timeline.content import sequence, fingerprint, parameters, user_parts, parts_in, MissingContent
from ccwa.timeline.types import ContextCandidates, ContextBudget, Relation, ObjectRef, Evidence, identity


def prefix_digests(values):
    """Same canonical JSON-list hash as fingerprint, linear in serialized input."""
    digest = hashlib.sha256(b"[")
    for index, value in enumerate(values):
        if index:
            digest.update(b",")
        digest.update(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
        complete = digest.copy()
        complete.update(b"]")
        yield complete.hexdigest()


class ContextIndex:
    def __init__(self, steps, reader):
        self.reader = reader
        self.steps = {step.step_id: step for step in steps}
        self.responses = defaultdict(list)
        self.prefixes = defaultdict(list)
        self.unavailable = set()
        for step in steps:
            scope = (step.source_id, step.identity_scope, step.upstream_scope)
            for response_id in step.parsed.response.response_ids:
                self.responses[scope + (response_id,)].append(step)
            try:
                request = sequence(step.parsed, "request", reader, content=False)
                for i in range(len(step.parsed.response.candidates)):
                    response = sequence(step.parsed, "response", reader, content=False, candidate=i)
                    if not response:
                        continue  # Error-only attempts are retries, not history predecessors.
                    full = request + response
                    key = scope + (step.parsed.protocol, len(full), fingerprint(full))
                    self.prefixes[key].append((step, i))
            except MissingContent:
                self.unavailable.add(step.step_id)


def _relation(step, predecessor, confidence="inferred", state="accepted", refs=(), alternatives=()):
    return Relation(identity("relation", "context", predecessor, step.step_id), "context",
                    ObjectRef("step", predecessor), ObjectRef("step", step.step_id), confidence,
                    (Evidence("server_reference" if confidence == "reported" else "exact_history", tuple(refs),
                              (ObjectRef("step", predecessor),), "context.exact"),),
                    state=state, alternatives=tuple(ObjectRef("step", item) for item in alternatives))


def _new_parts(step, consumed):
    ordered = []
    for box, part in parts_in(step.parsed, "request"):
        if box.parent_id is not None or box.role in {"system", "developer"}:
            continue
        if not ordered or ordered[-1][0] != box.container_id:
            ordered.append((box.container_id, []))
        ordered[-1][1].append(part.part_id)
    new = {pid for _, parts in ordered[consumed:] for pid in parts}
    return tuple(p.part_id for p in user_parts(step.parsed, new))


def find_predecessors(step, index, budget=None, checkpoint=None):
    budget = budget or ContextBudget()
    scope = (step.source_id, step.identity_scope, step.upstream_scope)
    reader = index.reader
    previous = next((p for p in step.parsed.request.server_history_refs if p.path == "/previous_response_id"), None)
    if previous and isinstance(previous.value, str):
        if step.upstream_scope in {"", "unknown"}:
            return ContextCandidates(step.step_id, (), (), (), "upstream_namespace_missing", 0, 0, 0)
        matches = [s for s in index.responses.get(scope + (previous.value,), ()) if s.step_id != step.step_id]
        ids = tuple(sorted(s.step_id for s in matches))
        if len(ids) == 1:
            return ContextCandidates(step.step_id, ids, (_relation(step, ids[0], "reported", refs=(previous.source_ref,)),),
                                     _new_parts(step, 0), None, 1, 0, 0)
        if ids:
            edges = tuple(_relation(step, value, "reported", "candidate", (previous.source_ref,), ids) for value in ids)
            return ContextCandidates(step.step_id, ids, edges, (), "ambiguous_response_id", len(ids), 0, 0)
        missing = "response:" + previous.value
        return ContextCandidates(step.step_id, (), (_relation(step, missing, "reported", "source_missing", (previous.source_ref,)),),
                                 (), "server_history_not_recorded", 0, 0, 0)
    try:
        request_hash = sequence(step.parsed, "request", reader, content=False)
        candidates = []
        for size, digest in enumerate(prefix_digests(request_hash), 1):
            key = scope + (step.parsed.protocol, size, digest)
            candidates.extend((prior, candidate, size) for prior, candidate in index.prefixes.get(key, ())
                              if prior.step_id != step.step_id and prior.order() < step.order()
                              and prior.parsed.request.model == step.parsed.request.model)
        # Ancestors with shorter exact histories are nested context, not competing
        # immediate predecessors. Compare longest first, never choose by recency.
        candidates.sort(key=lambda row: (-row[2], row[0].order(), row[1]))
        examined, count, matches = 0, 0, []
        remaining = 0
        for prior, candidate, size in candidates:
            if matches and size < matches[0][1]:
                break  # all equal-length candidates were checked; shorter ones cannot win
            if examined >= budget.candidates:
                remaining = sum(row[2] >= matches[0][1] for row in candidates[examined:]) if matches else len(candidates) - examined
                break
            if checkpoint and checkpoint() is False:
                return ContextCandidates(step.step_id, (), (), (), "cancelled", examined, len(candidates) - examined, count)
            # Bound bytes BEFORE asking the caller to materialize any text.
            need = sum(ref.utf8_bytes for obj in (step, prior) for part in obj.parsed.parts
                       for ref in part.payload.values() if hasattr(ref, "utf8_bytes"))
            if count + need > budget.text_bytes:
                remaining = sum(row[2] >= matches[0][1] for row in candidates[examined:]) if matches else len(candidates) - examined
                break
            count += need
            examined += 1
            request = sequence(step.parsed, "request", reader)
            actual = sequence(prior.parsed, "request", reader) + sequence(prior.parsed, "response", reader, candidate=candidate)
            if request[:size] == actual:
                matches.append((prior.step_id, size))
        ids = tuple(dict.fromkeys(step_id for step_id, _ in matches))
        if remaining:
            edges = tuple(_relation(step, value, state="candidate", alternatives=ids) for value in ids)
            return ContextCandidates(step.step_id, ids, edges, (), "candidate_budget_exceeded", examined, remaining, count)
        if len(ids) == 1:
            sid, size = matches[0]
            return ContextCandidates(step.step_id, (sid,), (_relation(step, sid),), _new_parts(step, size), None, examined, 0, count)
        if matches:
            edges = tuple(_relation(step, value, state="candidate", alternatives=ids) for value in ids)
            return ContextCandidates(step.step_id, ids, edges, (), "ambiguous_history", examined, 0, count)
        initial = len(request_hash) == 1 and request_hash[0]["role"] == "user" and bool(_new_parts(step, 0))
        return ContextCandidates(step.step_id, (), (), _new_parts(step, 0) if initial else (),
                                 "initial_input" if initial else "context_break", examined, 0, count)
    except MissingContent:
        return ContextCandidates(step.step_id, (), (), (), "content_unavailable", 0, 0, 0)
