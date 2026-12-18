# feature_ids: SEQ-01, SEQ-02, SEQ-03, SEQ-04
"""Immutable input/output contracts for explicit timeline rebuilds."""
from __future__ import annotations

from dataclasses import dataclass, field
from collections.abc import Mapping
from typing import Any
import hashlib

from ccwa.core.ids import encode_step_id
from ccwa.protocol.types import NormalizedExchange, ContentRef, to_dict

RULE_VERSION = "2026-12-18.3"


def identity(kind, *values):
    import json
    raw = json.dumps([RULE_VERSION, *values], ensure_ascii=False, separators=(",", ":"))
    return kind + "_" + hashlib.sha256(raw.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class TimePoint:
    run_id: str
    mono_ns: int | None = None
    utc_us: int | None = None


@dataclass(frozen=True)
class StepHeader:
    step_id: str
    source_id: str
    client: str
    client_version: str | None
    identity_scope: str | None
    started: TimePoint | None


@dataclass(frozen=True)
class Step:
    parsed: NormalizedExchange
    client: str = "unknown"
    client_version: str | None = None
    identity_scope: str | None = None
    upstream_scope: str = "unknown"
    path: str = ""
    day: str = ""
    started: TimePoint | None = None
    request_complete: TimePoint | None = None
    upstream_sent: TimePoint | None = None
    response_headers: TimePoint | None = None
    response_first_byte: TimePoint | None = None
    ended: TimePoint | None = None
    arrivals: tuple[tuple[int, TimePoint], ...] = ()
    order_utc_us: int | None = None
    status: str = "unknown"
    capture_state: str = "complete"
    # Request-body capture health alone; response gaps must not block
    # request-side comparisons.
    request_capture_state: str = "complete"
    clock_discontinuity: bool = False

    @property
    def step_id(self):
        return encode_step_id(self.parsed.exchange_key)

    @property
    def source_id(self):
        return str(self.parsed.exchange_key.source_id)

    def order(self):
        start = self.started
        wall = self.order_utc_us if self.order_utc_us is not None else start.utc_us if start else None
        return (wall if wall is not None else 0, start.run_id if start else "",
                start.mono_ns if start and start.mono_ns is not None else -1, self.step_id)


@dataclass(frozen=True)
class Evidence:
    rule_id: str
    source_refs: tuple[Any, ...] = ()
    compared_refs: tuple[Any, ...] = ()
    explanation_key: str = ""


@dataclass(frozen=True)
class IdentitySignal:
    type: str
    value: str
    namespace: str | None
    source_ref: Any
    client: str
    client_version: str | None
    detector_version: str = RULE_VERSION
    confidence: str = "reported"


@dataclass(frozen=True)
class Membership:
    session_id: str | None
    client_session_id: str | None
    actor_id: str | None
    confidence: str
    evidence: tuple[Evidence, ...]
    candidate_group_id: str | None = None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ObjectRef:
    type: str
    id: str


@dataclass(frozen=True)
class Relation:
    relation_id: str
    type: str
    from_ref: ObjectRef
    to_ref: ObjectRef
    confidence: str
    evidence: tuple[Evidence, ...]
    rule_version: str = RULE_VERSION
    state: str = "accepted"
    alternatives: tuple[ObjectRef, ...] = ()


@dataclass(frozen=True)
class RequestClassification:
    kind: str
    auxiliary: bool | None
    rule_id: str
    rule_version: str
    confidence: str
    evidence: tuple[Evidence, ...]
    candidates: tuple[str, ...] = ()
    reason: str | None = None


@dataclass(frozen=True)
class ContextCandidates:
    step_id: str
    predecessors: tuple[str, ...]
    relations: tuple[Relation, ...]
    new_input_part_ids: tuple[str, ...]
    reason: str | None
    examined: int
    remaining: int
    compared_bytes: int


@dataclass(frozen=True)
class ContextBudget:
    candidates: int = 64
    text_bytes: int = 64 * 1024 * 1024


@dataclass(frozen=True)
class Turn:
    turn_id: str
    branch_id: str
    input_refs: tuple[ObjectRef, ...]
    origin: str
    origin_basis: str
    boundary: str
    step_ids: tuple[str, ...]
    end_state: str = "unknown"
    coverage: tuple[str, ...] = ()


@dataclass(frozen=True)
class RetryGroup:
    step_ids: tuple[str, ...]
    confidence: str
    reason: str
    evidence: tuple[Evidence, ...]


@dataclass(frozen=True)
class TimingValue:
    value_ms: float | None
    basis: str
    quality: str
    missing_reason: str | None = None
    source_refs: tuple[Any, ...] = ()


@dataclass(frozen=True)
class Timing:
    upload: TimingValue
    response_headers: TimingValue
    first_byte: TimingValue
    first_text: TimingValue
    first_reasoning: TimingValue
    first_tool_call: TimingValue
    text_span: TimingValue
    reasoning_span: TimingValue
    communication_total: TimingValue


@dataclass(frozen=True)
class ToolCall:
    tool_call_id: str
    step_id: str
    part_id: str
    candidate_index: int
    ordinal: int
    call_id: str | None
    name: str | None
    execution: str
    input_ref: ContentRef
    parameters_ready_at: TimePoint | None
    state: str
    result_occurrences: tuple[str, ...] = ()
    pairing_evidence: tuple[Evidence, ...] = ()
    reasons: tuple[str, ...] = ()

    namespace: str | None = None


@dataclass(frozen=True)
class ResultOccurrence:
    occurrence_id: str
    step_id: str
    part_id: str
    call_id: str | None
    content_ref: ContentRef
    content_hash: str
    error_marker: str
    first_seen: TimePoint | None
    paired_tool_call_ids: tuple[str, ...]
    pairing_state: str
    candidate_tool_call_ids: tuple[str, ...] = ()
    duplicate_of: str | None = None


@dataclass(frozen=True)
class PairingResult:
    calls: tuple[ToolCall, ...]
    results: tuple[ResultOccurrence, ...]
    history_only: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class TimelineResult:
    rule_version: str
    memberships: Mapping[str, Membership]
    classifications: Mapping[str, RequestClassification]
    contexts: Mapping[str, ContextCandidates]
    relations: tuple[Relation, ...]
    turns: tuple[Turn, ...]
    retries: tuple[RetryGroup, ...]
    pairing: PairingResult
    timings: Mapping[str, Timing]
    sessions: tuple[Mapping[str, Any], ...]
    graph: Mapping[str, Any]
    coverage: Mapping[str, Any]
    thread_by_step: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def to_dict(self):
        return to_dict(self)
