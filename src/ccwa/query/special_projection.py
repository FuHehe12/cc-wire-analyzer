# feature_ids: PRO-06
"""Bounded security interpretation with links to captured submitted material."""
from urllib.parse import quote, urlencode

from ccwa.core.schema import object_schema
from ccwa.query.projections import part_index


def special_schema():
    text = {"type": "string"}
    optional = {"type": ["string", "null"]}
    count = {"type": "integer", "minimum": 0}
    content = object_schema({"part_id": text, "field": text, "read_link": text,
        "unicode_chars": {"type": ["integer", "null"]}, "utf8_bytes": count})
    material = object_schema({"kind": text, "source_ref": {"type": "object"},
        "unicode_chars": count, "utf8_bytes": count,
        "entry_count": {"type": ["integer", "null"]}, "read_link": optional})
    return {"oneOf": [{"type": "null"}, object_schema({
        "kind": text, "detector_version": text, "action": optional, "verdict": optional,
        "severity": {"type": ["integer", "null"], "minimum": 0, "maximum": 100},
        "arguments": {"oneOf": [{"type": "null"}, content]},
        "reasons": {"type": "array", "items": content},
        "sent_materials": {"type": "array", "items": material},
        "source_refs": {"type": "array", "items": {"type": "object"}},
        "source_refs_total": count, "source_refs_truncated": {"type": "boolean"},
        "parse_state": text})]}


def security_projection(step_id, normalized, snapshot_id):
    value = normalized.get("special") if normalized else None
    if not value:
        return None

    def link(ref):
        return f"/api/steps/{step_id}/parts/{quote(ref['part_id'], safe='')}?"+urlencode({
            "field": ref["field"], "snapshot_id": snapshot_id})

    def content(ref):
        return {name: ref[name] for name in ("part_id", "field", "unicode_chars", "utf8_bytes")} | {"read_link": link(ref)}

    indexed = part_index(normalized)
    materials = []
    for item in value["sent_materials"]:
        origin = item["source_ref"]
        # A captured material may occupy several parts. Link the matching first
        # part, while retaining its wire path and counts for explicit provenance.
        path = origin.get("json_pointer")
        match = next((candidate for candidate in indexed if any(
            source.get("direction") == origin.get("direction") and path is not None and
            (source.get("json_pointer") == path or (source.get("json_pointer") or "").startswith(path+"/"))
            for source in candidate["part"]["source_refs"])), None)
        materials.append(dict(item, entry_count=item.get("entry_count"), read_link=link(match["ref"]) if match else None))
    origins = value["source_refs"]
    return {name: value[name] for name in ("kind", "detector_version", "action", "verdict", "severity", "parse_state")} | {
        "arguments": content(value["arguments"]) if value["arguments"] else None,
        "reasons": [content(ref) for ref in value["reasons"]], "sent_materials": materials,
        "source_refs": origins[:16], "source_refs_total": len(origins), "source_refs_truncated": len(origins)>16}
