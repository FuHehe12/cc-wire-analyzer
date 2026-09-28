# feature_ids: TOOL-09, TOOL-03, NFR-09, NFR-10
"""Rule-based wire instruction candidates; no filesystem/client-log inference."""
import hashlib
from urllib.parse import quote, urlencode

from ccwa.query.cursors import canonical
from ccwa.query.projections import part_index

RULE_VERSION = "wire-instructions-1"
LIMITATIONS = ["rule_candidates_not_complete", "wire_location_not_original_file", "user_text_may_not_be_instruction"]


def extract(service, batch, state, row, parsed, day, root, context, check):
    containers = {item["container_id"]: item for item in parsed["request"]["containers"]}
    instruction_ids = set(parsed["request"]["instructions"])
    descriptions = {item["description_ref"]["read_ref"]: item for item in parsed["request"]["tools"] if item["description_ref"]}
    state["summary"].update(rules_version=RULE_VERSION, limitations=LIMITATIONS, exhaustive=False)
    for item in part_index(parsed):
        check()
        part, ref = item["part"], item["ref"]
        box = containers.get(part.get("container_id"))
        tool = descriptions.get(ref["read_ref"])
        if tool:
            kind, label = "tool_description", tool["name"]
            origins = [tool["source_ref"]]
        elif box and (box["container_id"] in instruction_ids or box["role"] in {"system", "developer"}):
            kind, label = "system", box["role"]
            origins = part["source_refs"]
        elif box and box["role"] == "user" and part["kind"] == "text" and (ref["unicode_chars"] or 0) >= 256:
            kind, label = "user_candidate", "user"
            origins = part["source_refs"]
        else:
            continue
        label = label or kind
        if not ref["unicode_chars"] or part["kind"] == "media" or part.get("payload", {}).get("visibility") in {"encrypted", "redacted", "signature"}:
            continue
        key = hashlib.sha256(canonical([kind, ref["content_hash"], ref["utf8_bytes"]])).hexdigest()
        link = f"/api/steps/{row['step_id']}/parts/{quote(ref['part_id'], safe='')}?"+urlencode({"field":ref["field"],"snapshot_id":context["snapshot_id"]})
        detail = {"kind": "occurrence", "step_id": row["step_id"], "source_id": row["source_id"],
            "part_id": ref["part_id"], "field": ref["field"], "label": label, "read_link": link,
            "source_refs": origins[:8], "source_refs_total": len(origins)}
        occurrence = row["step_id"]+":"+ref["read_ref"]
        if not batch.unique("detail/"+key, occurrence, detail):
            continue
        group = batch.get("items", key)
        if group is None:
            preview = service.derived.read_content(day, ref["read_ref"], root, 0, min(160, ref["unicode_chars"]))["text"]
            group = {"group_id":key, "kind":kind, "label":label, "content_hash":ref["content_hash"],
                "unicode_chars":ref["unicode_chars"], "utf8_bytes":ref["utf8_bytes"], "preview":preview,
                "preview_truncated":len(preview)<ref["unicode_chars"], "read_link":link, "occurrences":0, "step_count":0}
        group["occurrences"] += 1
        if batch.unique("steps/"+key, row["step_id"], {}):
            group["step_count"] += 1
        batch.put("items", key, group)
