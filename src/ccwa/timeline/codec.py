# feature_ids: SEQ-01, REC-04
"""Explicit allowlisted DTO codec for private timeline work records."""
from collections.abc import Mapping
from dataclasses import fields
from operator import attrgetter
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
origin_fields = attrgetter(*COLUMNS[protocol.OriginRef][1:])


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
        # Streaming deltas normally share one exchange, even when the decoded
        # and original positions differ. Mixed evidence keeps its own keys.
        if value and type(value[0]) is protocol.OriginRef:
            key = value[0].exchange_key
            if all(type(r) is protocol.OriginRef and r.exchange_key == key for r in value):
                return {"$origins": encode(key), "rows": [origin_fields(r) for r in value]}
        if len(value) > 1 and type(value[0]) is tuple and all(
                type(p) is tuple and len(p) == 2 and type(p[0]) is int and type(p[1]) is timeline.TimePoint
                for p in value):
            return {"$arrivals": [(i, t.run_id, t.mono_ns, t.utc_us) for i, t in value]}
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
    if "$origins" in value:
        key = decode(value["$origins"], uuids)
        if not isinstance(key, ExchangeKey) or not isinstance(value.get("rows"), list):
            raise ValueError("invalid timeline origin group")
        return tuple(protocol.OriginRef(key, direction, version, pointer, event,
            None if span is None else tuple(span), tuple(map(tuple, raw)), seq, mapping, operation, field, size)
            for direction, version, pointer, event, span, raw, seq, mapping, operation, field, size in value["rows"])
    if "$arrivals" in value:
        return tuple((i, timeline.TimePoint(run, mono, utc)) for i, run, mono, utc in value["$arrivals"])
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
