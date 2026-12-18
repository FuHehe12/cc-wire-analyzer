# feature_ids: PRO-05, SEQ-05, APP-04, TOOL-07
"""Small public projections; recorded text remains in the content repository."""
from urllib.parse import quote, urlencode

from ccwa.query.filtering import timestamp


# SSE deltas can have more source coordinates than content bytes.
SOURCE_PREVIEW = 4
CONTENT_REF_FIELDS = frozenset({"read_ref", "content_hash", "part_id", "field", "utf8_bytes"})


def source_page(origins, offset=0, limit=SOURCE_PREVIEW):
    shown = origins[offset:offset+limit]
    return {"source_refs": shown, "source_refs_total": len(origins),
            "source_refs_truncated": len(shown) < len(origins)}


def refs(value):
    if isinstance(value, dict):
        if "read_ref" in value and CONTENT_REF_FIELDS <= value.keys():
            yield value
            return
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return
    # Origin coordinates contain many scalar leaves, none can be a reference.
    for child in children:
        if isinstance(child, (dict, list)):
            yield from refs(child)


def status(record, normalized):
    parsed = normalized or {}
    coverage = parsed.get("coverage", {})
    return response_status(record, parsed.get("response", {}).get("errors"), coverage.get("state"), coverage.get("reasons", ()))


def response_status(record, errors, state, reasons):
    if not record.get("transport_end"):
        return "pending"
    if record["transport_end"] == "cancelled":
        return "cancelled"
    if record["transport_end"] != "normal":
        return "network_error"
    if (record.get("status_code") or 0) >= 400 or errors:
        return "upstream_error"
    if "protocol_terminal_missing" in reasons:
        return "interrupted"
    return "ok" if state == "complete" else "unknown"


def summary(record, normalized, annotation, membership=None):
    parsed = normalized or {}
    request, response = parsed.get("request", {}), parsed.get("response", {})
    relation = membership or {"state": "not_computed", "session_id": None, "turn_id": None, "actor_id": None}
    usage = response.get("usage", {})
    terminal = next((event["payload"].get("timing", {}) for event in reversed(record["events"])
                     if event["kind"] == "exchange_end"), {})
    start, end = terminal.get("request_started_ns"), terminal.get("response_finished_ns")
    duration = (end-start)/1_000_000 if start is not None and end is not None and end >= start else None
    special = parsed.get("special")
    return {"fields": "summary", "step_id": record["step_id"], "ingest_seq": record["ingest_seq"],
        "source_id": record["source_id"], "started_at": timestamp(record["started_utc_us"]),
        "capture_state": record["capture_state"], "parse_state": parsed.get("coverage", {}).get("state", "pending"),
        "fidelity": "reconstructed" if record.get("legacy") else "exact",
        "limitations": ["from_0.4", "http_bytes_not_recorded", "arrival_times_not_recorded"] if record.get("legacy") else [],
        "status": status(record, normalized), "client_session_id": None,
        "session_id": relation.get("session_id"), "turn_id": relation.get("turn_id"), "actor_id": relation.get("actor_id"),
        "thread_id": None, "thread_identity_state": None,
        "launch_id": record.get("launch_id"), "line_id": record.get("line_id"),
        "membership": relation["state"], "client": record["client_hint"],
        "protocol": parsed.get("protocol"), "provider": parsed.get("provider"), "model": request.get("model"),
        "kind": special["kind"] if special else "other", "upstream": record["upstream_safe"],
        "duration": duration, "usage": {name: usage.get(name) for name in
            ("input", "input_total", "output", "cache_read", "cache_write", "reasoning")},
        "preview": None, "changes": {"parameters": {"state": "unknown", "changed_names": [], "compared_step_id": None}},
        "annotation": {"star": annotation["star"], "revision": annotation["revision"]}}


def part_index(normalized):
    result, seen = [], set()
    for part in normalized["parts"]:
        for ref in refs(part["payload"]):
            if ref["read_ref"] in seen:
                continue
            seen.add(ref["read_ref"])
            result.append({"part": part, "ref": ref})
    for ref in refs(normalized):
        if ref["read_ref"] not in seen:
            seen.add(ref["read_ref"])
            result.append({"part": {"part_id": ref["part_id"], "kind": "metadata", "source_refs": []}, "ref": ref})
    return result


def descriptor_locations(normalized):
    """Indexes are zero-based within one direction/candidate's message sequence."""
    locations = {}
    groups = [("request", None, normalized["request"]["containers"])]
    groups.extend(("response", c["index"], c["containers"]) for c in normalized["response"]["candidates"])
    for direction, candidate, boxes in groups:
        message = 0
        for box in boxes:
            index = None
            if box["parent_id"] is None and box["raw_type"] not in {"metadata", "metadata_fields"}:
                index, message = message, message+1
            locations[box["container_id"]] = {"direction": direction, "candidate_index": candidate,
                "message_index": index, "role": box["role"]}
    return locations


def descriptors(step_id, normalized, snapshot_id, *, direction=None, preview_reader=None, new_input_ids=()):
    result = []
    locations = descriptor_locations(normalized)
    instructions = set(normalized["request"]["instructions"])
    tools = normalized["request"]["tools"]
    tool_refs = {ref["read_ref"]: tool for tool in tools for ref in (tool["description_ref"], tool["schema_ref"]) if ref}
    parameters = {item["path"]: item for item in normalized["request"]["parameters"]}
    for item in part_index(normalized):
        part, ref = item["part"], item["ref"]
        origins, payload = part["source_refs"], part.get("payload", {})
        tool = tool_refs.get(ref["read_ref"])
        if tool:
            origins = [tool["source_ref"]]
        where = locations.get(part.get("container_id"), {})
        directions = {origin["direction"] for origin in origins}
        actual = where.get("direction") or (next(iter(directions)) if len(directions) == 1 else None)
        if direction and actual != direction:
            continue
        params = {"field": ref["field"], "snapshot_id": snapshot_id}
        parameter = payload.get("parameter_path")
        name = parameter.rsplit("/", 1)[-1].replace("~1", "/").replace("~0", "~") if parameter else payload.get("name")
        if tool:
            name = tool["name"]
        if part["kind"] == "tool_definition" and payload.get("definition_index", len(tools)) < len(tools):
            name = tools[payload["definition_index"]]["name"]
        group = ("parameters" if parameter else "tools" if tool or part["kind"] == "tool_definition" else
                 "instructions" if part.get("container_id") in instructions else
                 actual if actual else "metadata")
        visibility = "signature" if ref["field"] == "signature_ref" else payload.get("visibility")
        readable = part["kind"] != "media" and visibility not in {"encrypted", "redacted", "signature"}
        preview = preview_reader(ref, 160) if preview_reader and readable else None
        result.append({"part_id": ref["part_id"], "field": ref["field"], "kind": part["kind"],
            "title_key": "content_kind."+part["kind"], "utf8_bytes": ref["utf8_bytes"],
            "unicode_chars": ref["unicode_chars"], "completeness": normalized["coverage"]["state"],
            "direction": actual, "container_id": part.get("container_id"), "role": where.get("role"),
            "message_index": where.get("message_index"), "candidate_index": where.get("candidate_index"),
            "ordinal": part.get("ordinal"), "parameter_path": parameter, "name": name, "group": group,
            "visibility": visibility or ("plain" if readable else None),
            "parameter_known": parameters[parameter]["known"] if parameter in parameters else None,
            "explanation_key": parameters[parameter]["explanation_key"] if parameter in parameters else None,
            "source_refs": origins[:16], "source_refs_total": len(origins), "source_refs_truncated": len(origins)>16,
            "preview": preview, "is_new_input": part["part_id"] in new_input_ids,
            "read_link": f"/api/steps/{step_id}/parts/{quote(ref['part_id'], safe='')}?{urlencode(params)}"})
    return result


def search_occurrences(normalized):
    roles = {box["container_id"]: box["role"] for box in normalized["request"]["containers"]}
    for candidate in normalized["response"]["candidates"]:
        roles.update({box["container_id"]: box["role"] for box in candidate["containers"]})
    for item in part_index(normalized):
        part, ref = item["part"], item["ref"]
        if part["kind"] == "media" or (part["kind"] == "reasoning" and
                (ref["field"] == "signature_ref" or part.get("payload", {}).get("visibility") in {"encrypted", "redacted", "signature"})):
            continue
        directions = {origin["direction"] for origin in part["source_refs"]}
        direction = "response" if "response" in directions else "request"
        kind = part["kind"]
        category = ("system" if roles.get(part.get("container_id")) in ("system", "developer") else
                    "tool_arguments" if kind in ("tool_call", "tool_use") else
                    "tool_results" if kind == "tool_result" else "reasoning" if kind == "reasoning" else
                    "tool_definitions" if kind == "tool_definition" or ref["field"] in ("description", "schema") else
                    "parameters" if kind in ("metadata", "parameter") else "text")
        yield {"ref": ref, "zone": direction+"."+category}
