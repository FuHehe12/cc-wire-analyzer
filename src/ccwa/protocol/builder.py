# feature_ids: PRO-01, PRO-02, PRO-04
"""Per-exchange construction state; deterministic identities and shared budgets."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import hashlib
import json

from ccwa.protocol.content import text_of, write_content
from ccwa.protocol.known import fields_for
from ccwa.protocol.origin import pointer
from ccwa.protocol.types import (Container, Part, ProtocolError, Termination,
                                 UnknownEntry, UsageSample, freeze, ParseStop, PARSER_VERSION)


@dataclass
class PartState:
    part_id: str
    container_id: str
    ordinal: int
    kind: str
    payload: dict = field(default_factory=dict)
    text: dict = field(default_factory=dict)
    refs: list = field(default_factory=list)
    unknowns: list = field(default_factory=list)


class Builder:
    def __init__(self, exchange, limits, sink, profile):
        self.exchange, self.limits, self.sink, self.profile = exchange, limits, sink, profile
        self.containers, self.parts, self.unknowns, self.errors = {}, {}, [], []
        self.samples, self.response_ids, self.reasons = [], [], []
        self.terminations = {}
        self.termination = Termination()
        self.retained = 0
        self.last_ref = None

    def identity(self, direction, path, kind="part"):
        seed = f"{self.exchange.exchange_key.source_id}/{self.exchange.exchange_key.exchange_id}/{PARSER_VERSION}/{direction}/{path}/{kind}"
        return kind + "_" + hashlib.sha256(seed.encode()).hexdigest()[:24]

    def claim(self, count):
        self.retained += count
        if self.retained > self.limits.memory_bytes:
            raise ParseStop("memory_budget_exceeded")

    def container(self, direction, path, role=None, raw_type="message", parent=None, candidate=0):
        cid = self.identity(direction, path, "container")
        if cid not in self.containers:
            self.claim(1024 + len(path) * 4)
            self.containers[cid] = {"direction": direction, "candidate": candidate,
                                    "parent": parent, "ordinal": len(self.containers),
                                    "role": role, "raw_type": raw_type, "parts": []}
        elif role is not None:
            self.containers[cid]["role"] = role
        return cid

    def part(self, cid, path, kind, ref):
        direction = self.containers[cid]["direction"]
        pid = self.identity(direction, path)
        if pid not in self.parts:
            self.claim(1024 + len(path) * 4)
            state = PartState(pid, cid, len(self.containers[cid]["parts"]), kind)
            self.parts[pid] = state
            self.containers[cid]["parts"].append(pid)
        state = self.parts[pid]
        if state.kind != kind:
            self.unknown_value(None, path, kind, ref=ref, reason="conflicting_part_type")
            return None
        state.refs.append(ref)
        self.claim(512)
        self.last_ref = ref
        return state

    def field(self, state, name, value, ref, operation="replace"):
        if state is None:
            return
        text = text_of(value)
        self.claim(len(text) * 4 + 512)
        if operation == "append":
            state.text.setdefault(name, []).append(text)
        else:
            previous = state.text.get(name, [])
            self.retained -= sum(len(x) * 4 for x in previous)
            state.text[name] = [text]
        ref = replace(ref, content_field=name, semantic_bytes=len(text.encode("utf-8")))
        state.refs.append(ref)
        self.last_ref = ref

    def content(self, part_id, name, value):
        return write_content(self.sink, part_id, name, value, self.limits.content_chunk)

    def unknown_value(self, doc, path, value, *, ref=None, reason="unknown_field", kind="field",
                      event_type=None, recognized=False):
        ref = ref or doc.ref(path)
        preview = text_of(value)
        entry = UnknownEntry(kind, path, ref, preview[:256], len(preview) > 256, event_type,
                             "recognized_not_rendered" if recognized else "unknown", reason,
                             "parser_gap" if recognized else "undetermined")
        self.claim(1536)
        self.unknowns.append(entry)
        self.last_ref = ref
        return entry

    def inspect(self, doc, value, path, context, *, full_chat=False):
        if not isinstance(value, dict):
            return
        allowed = fields_for(context, self.profile, full_chat=value if full_chat else None)
        for key, item in value.items():
            if key not in allowed:
                self.unknown_value(doc, pointer(path, key), item)
        for duplicate in doc.duplicates:
            if duplicate.rsplit("/", 1)[0] == path:
                self.unknown_value(doc, duplicate, "duplicate object key; final value used",
                                   reason="duplicate_json_key")

    def usage(self, doc, value, path, *, mode=None):
        if isinstance(value, dict):
            self.claim(len(text_of(value)) * 8 + 1024)
            self.samples.append(UsageSample(freeze(value), doc.ref(path), mode or self.profile.usage_mode))

    def error(self, doc, value, path="/error"):
        if value is None:
            return
        self.inspect(doc, value, path, "error")
        message = value.get("message", text_of(value)) if isinstance(value, dict) else text_of(value)
        code = value.get("code", value.get("type")) if isinstance(value, dict) else None
        ref = doc.ref(pointer(path, "message") if isinstance(value, dict) and "message" in value else path)
        pid = self.identity(doc.direction, f"{path}/event/{doc.source.event_index}", "error")
        self.errors.append(ProtocolError(str(code) if code is not None else None,
                                         self.content(pid, "message", message), ref))
        self.termination = Termination("interrupted", str(code) if code is not None else "error", False, ref)

    def terminate(self, raw, ref, candidate=None, terminal=False):
        reason = termination_reason(raw)
        term = Termination(reason, raw, terminal, ref)
        if candidate is not None:
            self.terminations[candidate] = term
        else:
            self.termination = term
        return term

    def containers_for(self, direction, candidate=None):
        return tuple(Container(cid, c["parent"], c["ordinal"], c["role"], c["raw_type"], tuple(c["parts"]))
                     for cid, c in self.containers.items() if c["direction"] == direction
                     and (candidate is None or c["candidate"] == candidate))

    def finish_parts(self):
        result = []
        for state in self.parts.values():
            payload = dict(state.payload)
            for name, pieces in state.text.items():
                text = "".join(pieces)
                payload[name] = self.content(state.part_id, name, text)
                if name == "arguments" and payload.get("argument_format") != "text":
                    try:
                        # Apply the same depth/memory bound to embedded JSON.
                        from ccwa.protocol.origin import Document, SourceMap
                        doc = Document(text.encode(), SourceMap((), ()), self.exchange.exchange_key,
                                       "response", self.limits)
                        payload["parsed_arguments"] = freeze(doc.value)
                        payload["argument_error"] = None
                    except ParseStop as exc:
                        payload["parsed_arguments"] = None
                        payload["argument_error"] = str(exc)
            result.append(Part(state.part_id, state.container_id, state.ordinal, state.kind,
                               freeze(payload), tuple(state.refs), tuple(state.unknowns)))
        return tuple(result)


def termination_reason(raw):
    if raw in {"end_turn", "stop_sequence", "stop", "completed"}:
        return "normal"
    if raw in {"tool_use", "tool_calls", "function_call"}:
        return "tool_call"
    if raw in {"max_tokens", "length", "max_output_tokens", "max_messages", "model_context_window_exceeded"}:
        return "length"
    if raw in {"refusal", "content_filter", "sensitive"}:
        return "safety"
    if raw in {"error", "failed", "cancelled", "aborted", "network_error", "insufficient_system_resource", "steered"}:
        return "interrupted"
    return "unknown"
