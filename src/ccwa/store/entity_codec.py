# feature_ids: REC-04, REC-06, APP-04
"""Versioned cache entity encoding and bounded list metadata, independent of facts."""
import json
import zlib
from collections import Counter

from ccwa.core.errors import AppError
from ccwa.store.db import canonical, transaction


def schema(connection, *, upgrade=False):
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version not in (1, 2):
        raise AppError("source_unavailable", details={"reason":"unsupported_schema", "version":version})
    if version == 1 and upgrade:
        with transaction(connection):
            connection.execute("ALTER TABLE entities ADD COLUMN payload_codec TEXT NOT NULL DEFAULT 'json'")
            connection.execute("ALTER TABLE entities ADD COLUMN compact_json TEXT")
            connection.execute("PRAGMA user_version=2")
        version = 2
    return version


def encode(value):
    text = canonical(value)
    raw = text.encode("utf-8")
    packed = zlib.compress(raw, 3) if len(raw) >= 1024 else raw
    return (packed, "zlib-json-v1") if len(packed) < len(raw) else (text, "json")


def decode(value, codec):
    try:
        if codec == "json":
            return json.loads(value)
        if codec == "zlib-json-v1":
            return json.loads(zlib.decompress(value))
    except (ValueError, TypeError, zlib.error):
        raise AppError("integrity_failed", details={"reason":"cache_entity_encoding"}) from None
    raise AppError("source_unavailable", details={"reason":"unsupported_entity_encoding"})


def protocol_summary(value):
    parsed = value["normalized"]
    parts = parsed["parts"]
    excluded = Counter()
    names, tools = set(), []
    for part in parts:
        reason = "media" if part["kind"] == "media" else part.get("payload", {}).get("visibility")
        if reason in {"media", "encrypted", "redacted", "signature"}:
            excluded[reason] += 1
        if part["kind"] == "tool_call":
            # Filters test membership. Counts and positions use the full entity.
            name = part.get("payload", {}).get("name")
            if name is None or isinstance(name, str):
                if name in names:
                    continue
                names.add(name)
            tools.append({"kind": "tool_call", "payload": {"name": name}})
    return parsed | {
        "request":{k:v for k,v in parsed["request"].items() if k != "containers"},
        "response":{k:v for k,v in parsed["response"].items() if k != "candidates"},
        "parts": tools, "_search_excluded": dict(excluded)}


def _tool_groups(value):
    # Results from one step share its observation time. Keep the grouping
    # inputs in order, without content references or per-occurrence evidence.
    results = value["results"]
    seen = results[0]["first_seen"] if results else None
    paired = []
    for result in results:
        ids = result["paired_tool_call_ids"]
        if result["pairing_state"] != "paired" or len(ids) != 1 or result["first_seen"] != seen:
            return None  # The full timeline retains ambiguous and unmatched cases.
        paired.append([ids[0], result["occurrence_id"], result["duplicate_of"], result["error_marker"],
                       result["content_ref"]["utf8_bytes"]])
    return {"first_seen": seen, "paired": paired,
            "history_only": [{k: h.get(k) for k in ("name", "namespace")} for h in value["history_only"]]}


def timeline_summary(value):
    return {key: value[key] for key in ("membership", "turn", "client", "input_preview", "preview_basis", "classification")} | {
        "thread": value.get("thread"),
        "turn_ordinal": value["turn_ordinal"],
        "calls": [{k: c.get(k) for k in ("tool_call_id", "name", "namespace", "state")} for c in value["calls"]],
        "tool_groups": _tool_groups(value),
        "edge_types": sorted({edge["type"] for edge in value["edges"]}),
        "changes": {"parameter_changes": value["changes"]["parameter_changes"]}}
