# feature_ids: PRO-01, PRO-02, PRO-04
"""Immutable protocol DTOs. Missing facts are None, never invented defaults."""
from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from collections.abc import Iterable, Mapping
from functools import lru_cache
from types import MappingProxyType
from typing import Any, Callable, Protocol
from uuid import UUID

from ccwa.core.ids import ExchangeKey

PARSER_VERSION = "0.5.4"


def freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    return value


@lru_cache(maxsize=128)
def _field_names(cls):
    return tuple(f.name for f in fields(cls))


def to_dict(value: Any) -> Any:
    """Explicit, JSON-compatible DTO projection (also works with MappingProxy)."""
    if value is None or type(value) in (str, int, bool, float):
        return value
    if is_dataclass(value):
        names = _field_names(value if isinstance(value, type) else type(value))
        return {name: to_dict(getattr(value, name)) for name in names}
    if isinstance(value, Mapping):
        return {k: to_dict(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_dict(v) for v in value]
    return str(value) if isinstance(value, UUID) else value


@dataclass(frozen=True)
class WireChunk:
    data: bytes
    raw_offset: int = 0
    arrival_seq: int | None = 0  # None denotes offline reconstructed bytes, never a measured arrival.


@dataclass(frozen=True)
class ExchangeInput:
    exchange_key: ExchangeKey
    request: Iterable[WireChunk]
    response: Iterable[WireChunk]
    path: str
    request_headers: tuple[tuple[str, str], ...] = ()
    response_headers: tuple[tuple[str, str], ...] = ()
    upstream: str = ""
    status_code: int | None = 200
    request_complete: bool = True
    response_complete: bool = True
    generation_id: str = "protocol-only"
    raw_watermark: int = 0
    request_bytes: int | None = None
    response_bytes: int | None = None


@dataclass(frozen=True)
class ParserLimits:
    read_chunk: int = 64 * 1024
    event_bytes: int = 8 * 1024 * 1024
    decoded_bytes: int = 256 * 1024 * 1024
    json_depth: int = 128
    memory_bytes: int = 64 * 1024 * 1024
    content_chunk: int = 32 * 1024
    detect_prefix: int = 256 * 1024
    checkpoint_events: int = 50

    def __post_init__(self):
        if any(type(getattr(self, f.name)) is not int or getattr(self, f.name) <= 0
               for f in fields(self)):
            raise ValueError("parser limits must be positive integers")


class ParseStop(Exception):
    """Bounded, expected degradation, not a capture failure."""


@dataclass(frozen=True)
class OriginRef:
    exchange_key: ExchangeKey
    direction: str
    parser_version: str = PARSER_VERSION
    json_pointer: str | None = None
    event_index: int | None = None
    decoded_span: tuple[int, int] | None = None
    raw_spans: tuple[tuple[int, int], ...] = ()
    ready_arrival_seq: int | None = None
    mapping: str = "exact"
    operation: str = "finalize"
    content_field: str | None = None
    semantic_bytes: int | None = None


@dataclass(frozen=True)
class ContentRef:
    part_id: str
    field: str
    utf8_bytes: int
    unicode_chars: int | None
    content_hash: str
    read_ref: str


class ContentSink(Protocol):
    """Caller owns lifetime/transaction; callback must not publish partial DTOs."""
    def put(self, ref: ContentRef, chunks: Iterable[bytes]) -> None: ...


@dataclass(frozen=True)
class UnknownEntry:
    kind: str
    protocol_path: str
    source_ref: OriginRef
    preview: str
    preview_truncated: bool
    event_type: str | None = None
    handling: str = "unknown"
    reason_code: str = "unknown_field"
    responsibility: str = "undetermined"


@dataclass(frozen=True)
class Part:
    part_id: str
    container_id: str
    ordinal: int
    kind: str
    payload: Mapping[str, Any]
    source_refs: tuple[OriginRef, ...]
    unknowns: tuple[UnknownEntry, ...] = ()


@dataclass(frozen=True)
class Container:
    container_id: str
    parent_id: str | None
    ordinal: int
    role: str | None
    raw_type: str
    part_ids: tuple[str, ...]


@dataclass(frozen=True)
class ToolDefinition:
    tool_key: str
    name: str | None
    namespace: str | None
    description_ref: ContentRef | None
    schema_ref: ContentRef | None
    source_ref: OriginRef


@dataclass(frozen=True)
class Parameter:
    path: str
    value: Any
    explanation_key: str | None
    known: bool
    source_ref: OriginRef


@dataclass(frozen=True)
class Termination:
    reason: str = "unknown"
    raw_reason: str | None = None
    terminal_event_seen: bool = False
    event_ref: OriginRef | None = None


@dataclass(frozen=True)
class ProtocolError:
    code: str | None
    message_ref: ContentRef
    source_ref: OriginRef
    severity: str = "error"


@dataclass(frozen=True)
class UsageSample:
    value: Mapping[str, Any]
    source_ref: OriginRef
    mode: str = "snapshot"


@dataclass(frozen=True)
class Usage:
    input: int | None
    input_total: int | None
    output: int | None
    cache_read: int | None
    cache_write: int | None
    reasoning: int | None
    raw_samples: tuple[UsageSample, ...]
    rule_id: str
    anomalies: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParsedRequest:
    model: str | None = None
    instructions: tuple[str, ...] = ()
    tools: tuple[ToolDefinition, ...] = ()
    containers: tuple[Container, ...] = ()
    parameters: tuple[Parameter, ...] = ()
    server_history_refs: tuple[Parameter, ...] = ()


@dataclass(frozen=True)
class Candidate:
    index: int
    containers: tuple[Container, ...]
    termination: Termination


@dataclass(frozen=True)
class ParsedResponse:
    response_ids: tuple[str, ...]
    candidates: tuple[Candidate, ...]
    usage: Usage
    termination: Termination
    errors: tuple[ProtocolError, ...]


@dataclass(frozen=True)
class ParseCoverage:
    state: str
    raw_bytes_available: int
    decoded_bytes: int
    events_seen: int
    events_parsed: int
    unknown_count: int
    stopped_at: OriginRef | None = None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProtocolSelection:
    protocol: str | None
    provider: str | None
    confidence: str
    evidence: tuple[str, ...]
    conflicts: tuple[str, ...] = ()


@dataclass(frozen=True)
class SpecialRequest:
    kind: str
    detector_version: str
    action: str | None
    arguments: ContentRef | None
    verdict: str | None
    severity: int | None
    reasons: tuple[ContentRef, ...]
    sent_materials: tuple[Mapping[str, Any], ...]
    source_refs: tuple[OriginRef, ...]
    parse_state: str


@dataclass(frozen=True)
class NormalizedExchange:
    exchange_key: ExchangeKey
    generation_id: str
    raw_watermark: int
    parser_version: str
    dialect_version: str
    known_set_version: str
    protocol: str | None
    provider: str | None
    detection_evidence: tuple[str, ...]
    detection_conflicts: tuple[str, ...]
    request: ParsedRequest
    response: ParsedResponse
    parts: tuple[Part, ...]
    coverage: ParseCoverage
    unknowns: tuple[UnknownEntry, ...]
    errors: tuple[ProtocolError, ...]
    client_signals: tuple[Mapping[str, Any], ...]
    special: SpecialRequest | None = None
    # Convenience adapter for tests/small readers; empty when a sink is injected.
    content: Mapping[str, tuple[bytes, ...]] | None = None

    def to_dict(self) -> dict:
        # Text chunks belong to the content repository, not to a JSON envelope.
        return {f.name: to_dict(getattr(self, f.name)) for f in fields(self)
                if f.name != "content"}
