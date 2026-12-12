# feature_ids: SEQ-01, REC-04
"""Explicit allowlisted DTO codec for private timeline work records."""
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from uuid import UUID
import base64

from ccwa.core.ids import ExchangeKey
from ccwa.protocol import types as protocol
from ccwa.timeline import types as timeline

TYPES = {cls.__name__: cls for cls in (
    ExchangeKey, protocol.OriginRef, protocol.ContentRef, protocol.UnknownEntry,
    protocol.Part, protocol.Container, protocol.ToolDefinition, protocol.Parameter,
    protocol.Termination, protocol.ProtocolError, protocol.UsageSample, protocol.Usage,
    protocol.ParsedRequest, protocol.Candidate, protocol.ParsedResponse,
    protocol.ParseCoverage, protocol.ProtocolSelection, protocol.SpecialRequest, protocol.NormalizedExchange,
    timeline.TimePoint, timeline.StepHeader, timeline.Step, timeline.Evidence, timeline.IdentitySignal,
    timeline.Membership, timeline.ObjectRef, timeline.Relation, timeline.RequestClassification,
    timeline.ContextCandidates, timeline.Turn, timeline.RetryGroup, timeline.TimingValue,
    timeline.Timing, timeline.ToolCall, timeline.ResultOccurrence)}


def encode(value):
    if is_dataclass(value):
        return {"$dto": type(value).__name__, "fields": {f.name: encode(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, UUID):
        return {"$uuid": str(value)}
    if isinstance(value, bytes):
        return {"$bytes": base64.b64encode(value).decode("ascii")}
    if isinstance(value, Mapping):
        return {"$map": [[encode(k), encode(v)] for k, v in value.items()]}
    if isinstance(value, (list, tuple)):
        return {"$tuple": [encode(item) for item in value]}
    return value


def decode(value):
    if not isinstance(value, dict):
        return value
    if "$uuid" in value:
        return UUID(value["$uuid"])
    if "$bytes" in value:
        return base64.b64decode(value["$bytes"], validate=True)
    if "$map" in value:
        return {decode(k): decode(v) for k, v in value["$map"]}
    if "$tuple" in value:
        return tuple(decode(item) for item in value["$tuple"])
    if "$dto" in value:
        name = value["$dto"]
        cls = TYPES.get(name)
        if cls is None:
            raise ValueError("unknown timeline work DTO")
        return cls(**{k: decode(v) for k, v in value["fields"].items()})
    raise ValueError("unknown timeline work value")
