# feature_ids: SEQ-01, REC-04
"""Explicit allowlisted DTO codec for private timeline work records."""
from collections.abc import Mapping
from dataclasses import fields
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


COLUMNS = {cls: tuple(f.name for f in fields(cls)) for cls in TYPES.values()}


def encode(value):
    cls = type(value)
    if value is None or cls in (str, bool, int, float):
        return value
    if cls in COLUMNS:
        return {"$dto": cls.__name__, "fields": [encode(getattr(value, name)) for name in COLUMNS[cls]]}
    if isinstance(value, UUID):
        return {"$uuid": str(value)}
    if isinstance(value, bytes):
        return {"$bytes": base64.b64encode(value).decode("ascii")}
    if isinstance(value, Mapping):
        return {"$map": [[encode(k), encode(v)] for k, v in value.items()]}
    if isinstance(value, (list, tuple)):
        return {"$tuple": [encode(item) for item in value]}
    raise ValueError("unknown timeline work value")


def decode(value, uuids=None):
    if not isinstance(value, dict):
        return value
    if "$dto" in value:
        cls = TYPES.get(value["$dto"])
        if cls is None:
            raise ValueError("unknown timeline work DTO")
        items = value["fields"]
        if not isinstance(items, list) or len(items) != len(COLUMNS[cls]):
            raise ValueError("invalid timeline work fields")
        if cls is timeline.Step:
            # Origins repeat the two exchange UUIDs. Share them within this step only.
            uuids = {}
        return cls(*[decode(v, uuids) if isinstance(v, dict) else v for v in items])
    if "$uuid" in value:
        raw = value["$uuid"]
        if uuids is None:
            return UUID(raw)
        if raw not in uuids:
            uuids[raw] = UUID(raw)
        return uuids[raw]
    if "$bytes" in value:
        return base64.b64decode(value["$bytes"], validate=True)
    if "$map" in value:
        return {decode(k, uuids): decode(v, uuids) for k, v in value["$map"]}
    if "$tuple" in value:
        return tuple(decode(item, uuids) for item in value["$tuple"])
    raise ValueError("unknown timeline work value")
