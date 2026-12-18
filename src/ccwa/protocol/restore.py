# feature_ids: PRO-01, PRO-02, REC-04
"""Restore our versioned JSON projection without importing runtime services."""
from types import MappingProxyType

from ccwa.core.ids import ExchangeKey
from ccwa.protocol import types as t


def origin(value, record_key=None):
    if value is None:
        return None
    data = dict(value)
    if record_key is not None and data["exchange_key"] == record_key[0]:
        data["exchange_key"] = record_key[1]
    else:
        data["exchange_key"] = ExchangeKey(**data["exchange_key"])
    data["raw_spans"] = tuple(tuple(pair) for pair in data["raw_spans"])
    if data["decoded_span"] is not None:
        data["decoded_span"] = tuple(data["decoded_span"])
    return t.OriginRef(**data)


def payload(value):
    if isinstance(value, dict):
        if set(value) == {"part_id", "field", "utf8_bytes", "unicode_chars", "content_hash", "read_ref"}:
            return t.ContentRef(**value)
        # Descendants are already immutable. Freeze only this newly built level.
        return MappingProxyType({key: payload(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(payload(item) for item in value)
    return value


def unknown(value):
    return t.UnknownEntry(**(value | {"source_ref": origin(value["source_ref"])}))


def error(value):
    return t.ProtocolError(**(value | {"source_ref": origin(value["source_ref"]),
                                      "message_ref": payload(value["message_ref"])}))


def parameter(value):
    return t.Parameter(**(value | {"source_ref": origin(value["source_ref"]), "value": payload(value["value"])}))


def boxes(values):
    return tuple(t.Container(**(value | {"part_ids": tuple(value["part_ids"])})) for value in values)


def termination(value):
    return t.Termination(**(value | {"event_ref": origin(value["event_ref"])}))


def restore(value):
    """Round-trip a NormalizedExchange.to_dict result; cache versions are caller checked."""
    data = dict(value)
    data["exchange_key"] = ExchangeKey(**data["exchange_key"])
    request = data["request"]
    tools = tuple(t.ToolDefinition(**(item | {"description_ref": payload(item["description_ref"]),
        "schema_ref": payload(item["schema_ref"]), "source_ref": origin(item["source_ref"])})) for item in request["tools"])
    data["request"] = t.ParsedRequest(request["model"], tuple(request["instructions"]), tools,
        boxes(request["containers"]), tuple(map(parameter, request["parameters"])),
        tuple(map(parameter, request["server_history_refs"])))
    response = data["response"]
    usage = response["usage"]
    samples = tuple(t.UsageSample(payload(s["value"]), origin(s["source_ref"]), s["mode"]) for s in usage["raw_samples"])
    candidates = tuple(t.Candidate(c["index"], boxes(c["containers"]), termination(c["termination"])) for c in response["candidates"])
    data["response"] = t.ParsedResponse(tuple(response["response_ids"]), candidates,
        t.Usage(**(usage | {"raw_samples": samples, "anomalies": tuple(usage["anomalies"])})),
        termination(response["termination"]), tuple(map(error, response["errors"])))
    # Streaming parts may have thousands of references to this same exchange.
    record_key = value["exchange_key"], data["exchange_key"]
    data["parts"] = tuple(t.Part(**(part | {"payload": payload(part["payload"]),
        "source_refs": tuple(origin(ref, record_key) for ref in part["source_refs"]),
        "unknowns": tuple(map(unknown, part["unknowns"]))}))
        for part in data["parts"])
    coverage = data["coverage"]
    data["coverage"] = t.ParseCoverage(**(coverage | {"stopped_at": origin(coverage["stopped_at"]), "reasons": tuple(coverage["reasons"])}))
    for name in ("detection_evidence", "detection_conflicts"):
        data[name] = tuple(data[name])
    data["unknowns"] = tuple(map(unknown, data["unknowns"]))
    data["errors"] = tuple(map(error, data["errors"]))
    data["client_signals"] = payload(data["client_signals"])
    if data["special"]:
        special = data["special"]
        data["special"] = t.SpecialRequest(**(special | {"arguments": payload(special["arguments"]),
            "reasons": tuple(map(payload, special["reasons"])), "sent_materials": payload(special["sent_materials"]),
            "source_refs": tuple(map(origin, special["source_refs"]))}))
    return t.NormalizedExchange(**data)
