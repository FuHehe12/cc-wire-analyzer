# feature_ids: SEQ-01, SEQ-02, TOOL-01
"""Scoped call pairing with disk indexes for calls, occurrences and ancestry."""
from dataclasses import replace
from collections import OrderedDict
import json

from ccwa.protocol.types import ContentRef
from ccwa.protocol.types import to_dict
from ccwa.timeline.content import parts_in
from ccwa.timeline.timing import ready_at
from ccwa.timeline.types import ToolCall, ResultOccurrence, Evidence, ObjectRef, Relation, identity
from ccwa.timeline.signals.opencode import VERIFIED


def call_scope(step, call_id):
    return (step.source_id, step.identity_scope, call_id)


class PairIndex:
    """Immutable pairing metadata; at most 1 MiB serialized, no history DTOs."""
    def __init__(self, work):
        self.work, self.cache, self.bytes = work, OrderedDict(), 0

    def get(self, bucket, sid):
        key = (bucket, sid)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key][0]
        value = self.work.get(bucket, sid)
        if bucket == "contexts":
            value = value.reason
        size = len(json.dumps(to_dict(value), ensure_ascii=False).encode())+len(sid)+64
        if size <= 16384:
            while self.cache and self.bytes+size > 1048576:
                _, (_, old_size) = self.cache.popitem(last=False)
                self.bytes -= old_size
            self.cache[key] = value, size
            self.bytes += size
        return value

    def ancestor(self, parent, child):
        a, b = self.get("ancestry", parent), self.get("ancestry", child)
        return parent != child and a is not None and b is not None and a[0] <= b[0] < a[1]


def collect(work):
    for step in work.steps():
        if work.get("contexts", step.step_id).reason == "content_unavailable":
            continue
        candidate_for = {box.container_id: candidate.index for candidate in step.parsed.response.candidates for box in candidate.containers}
        for position, (box, part) in enumerate(parts_in(step.parsed, "response")):
            if part.kind == "tool_call" and isinstance(part.payload.get("arguments"), ContentRef):
                cid = identity("call", step.step_id, candidate_for[box.container_id], part.part_id, part.ordinal)
                call = ToolCall(cid, step.step_id, part.part_id, candidate_for[box.container_id], part.ordinal,
                    part.payload.get("call_id"), part.payload.get("name"), part.payload.get("execution", "unknown"),
                    part.payload["arguments"], ready_at(step, part), "pending", namespace=part.payload.get("namespace"))
                work.put("calls", cid, call)
                work.link("calls_scope", call_scope(step, call.call_id), (step.step_id, f"{position:020d}", cid), cid, work.get("order", step.step_id))
                work.link("step_calls", step.step_id, cid, cid, position)
        position = 0
        for direction in ("request", "response"):
            for _, part in parts_in(step.parsed, direction):
                position += 1
                if part.kind == "tool_call" and direction == "request":
                    work.link("history", step.step_id, part.part_id, part)
                if part.kind != "tool_result" or not isinstance(part.payload.get("content"), ContentRef):
                    continue
                content = part.payload["content"]
                occurrence = ResultOccurrence(identity("result", step.step_id, part.part_id), step.step_id, part.part_id,
                    part.payload.get("call_id"), content, content.content_hash, part.payload.get("error_marker", "unknown"),
                    step.started, (), "unmatched")
                work.link("step_results", step.step_id, occurrence.occurrence_id, (occurrence, direction), position)


def eligible(index, step, member, call, direction):
    owner = index.get("members", call.step_id)
    if not call.call_id:
        return False
    if call.execution == "server":
        return direction == "response" and call.step_id == step.step_id
    if direction != "request" or index.get("order", call.step_id) >= index.get("order", step.step_id):
        return False
    if member.actor_id and owner.actor_id and member.actor_id != owner.actor_id:
        return False
    return bool(member.actor_id and member.actor_id == owner.actor_id or index.ancestor(call.step_id, step.step_id)
        or member.session_id and member.session_id == owner.session_id)


def pair(work, reader):
    collect(work)
    index = PairIndex(work)
    for step in work.steps():
        sid, member = step.step_id, index.get("members", step.step_id)
        for position, (result, direction) in enumerate(work.linked("step_results", sid)):
            candidates = []
            if result.call_id:
                for cid in work.linked("calls_scope", call_scope(step, result.call_id)):
                    call = index.get("calls", cid)
                    if eligible(index, step, member, call, direction):
                        candidates.append(cid)
            branch = [cid for cid in candidates if index.ancestor(index.get("calls", cid).step_id, sid)]
            ids = tuple(branch or candidates)
            state = "paired" if len(ids) == 1 else "ambiguous" if ids else "unmatched"
            if not ids and result.call_id and any(p.payload.get("call_id") == result.call_id for p in work.linked("history", sid)):
                state = "history_only"
            if len(ids) == 1:
                call = index.get("calls", ids[0])
                if call.execution != "server":
                    owner = index.get("members", call.step_id)
                    prior = index.ancestor(call.step_id, sid)
                    if not member.actor_id and work.count("actors", member.session_id) > 1 and not prior:
                        state = "ambiguous"
                    if index.get("contexts", sid) in {"ambiguous_history", "candidate_budget_exceeded"} and not prior and not (member.actor_id and member.actor_id == owner.actor_id):
                        state = "ambiguous"
            updated = replace(result, paired_tool_call_ids=ids if state == "paired" else (), pairing_state=state,
                candidate_tool_call_ids=ids if state == "ambiguous" else ())
            if state == "paired":
                duplicate = None
                for prior in work.linked("paired_results", ids[0]):
                    if prior.content_hash == result.content_hash and prior.content_ref.utf8_bytes == result.content_ref.utf8_bytes and reader(prior.content_ref) == reader(result.content_ref):
                        duplicate = prior.occurrence_id
                        break
                updated = replace(updated, duplicate_of=duplicate)
                work.link("paired_results", ids[0], (sid, f"{position:020d}", result.occurrence_id), updated, work.get("order", sid))
            work.link("results", sid, result.occurrence_id, updated, position)
        for part in work.linked("history", sid):
            possible = False
            if part.payload.get("call_id"):
                for cid in work.linked("calls_scope", call_scope(step, part.payload["call_id"])):
                    call = index.get("calls", cid)
                    owner = index.get("members", call.step_id)
                    if index.get("order", call.step_id) < index.get("order", sid) and (member.actor_id and owner.actor_id == member.actor_id or index.ancestor(call.step_id, sid)
                        or member.session_id and owner.session_id == member.session_id and not (member.actor_id and owner.actor_id and member.actor_id != owner.actor_id)):
                        possible = True
                        break
            if not possible:
                work.link("history_only", sid, part.part_id, {"step_id": sid, "part_id": part.part_id,
                    "call_id": part.payload.get("call_id"), "name": part.payload.get("name"), "namespace": part.payload.get("namespace"), "state": "history_only"})


def completed_call(work, cid):
    call = work.get("calls", cid)
    matches = tuple(work.linked("paired_results", cid))
    evidence = tuple(Evidence("unique_scoped_call_id", compared_refs=(ObjectRef("call", cid), ObjectRef("part", r.part_id)), explanation_key="tool.pairing") for r in matches)
    return replace(call, state="paired" if matches else "pending", result_occurrences=tuple(r.occurrence_id for r in matches),
        pairing_evidence=evidence, reasons=("multiple_distinct_results",) if sum(r.duplicate_of is None for r in matches) > 1 else ())


def triggers(work, reader):
    for step in work.steps():
        member = work.get("members", step.step_id)
        if member.client_session_id and member.session_id:
            work.link("child_sessions", call_scope(step, member.client_session_id), member.session_id, member.session_id)
    for step in work.steps():
        if step.client != "opencode" or step.client_version not in VERIFIED:
            continue
        for result in work.linked("results", step.step_id):
            if result.pairing_state != "paired":
                continue
            call = work.get("calls", result.paired_tool_call_ids[0])
            if call.name != "subagent":
                continue
            try:
                value = json.loads(reader(result.content_ref))
            except (ValueError, UnicodeError):
                continue
            child_id = value.get("sessionID") if isinstance(value, dict) else None
            if not isinstance(child_id, str) or not child_id:
                continue
            parent = work.get("members", call.step_id).session_id
            candidates = []
            for child in work.linked("child_sessions", call_scope(step, child_id)):
                if work.has("parent_pairs", (parent, child)):
                    candidates.append(child)
                    if len(candidates) == 2:
                        break
            if len(candidates) != 1:
                continue
            part = next(p for p in step.parsed.parts if p.part_id == result.part_id)
            relation = Relation(identity("relation", "trigger", call.tool_call_id, candidates[0]), "trigger",
                ObjectRef("call", call.tool_call_id), ObjectRef("session", candidates[0]), "reported",
                (Evidence("opencode_structured_session_result", part.source_refs, (ObjectRef("call", call.tool_call_id),), "relation.tool_trigger"),))
            work.put("relations", relation.relation_id, relation)
