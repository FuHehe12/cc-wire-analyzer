# feature_ids: SEQ-01, SEQ-04, SEQ-05, TOOL-01
"""Adapters and small projections; no inference from ingestion adjacency."""
from itertools import islice

from ccwa.core.client_identity import wire_client
from ccwa.protocol.types import ContentRef, to_dict
from ccwa.timeline.content import parameters, system_texts, read_text, parts_in
from ccwa.timeline.threads import RELATION_TYPES
from ccwa.timeline.types import Step, TimePoint, identity
from ccwa.query.projections import response_status


def step_from_record(record, parsed):
    """Only saved clock observations and verified user-agent shapes supply time/version."""
    run = record["run_id"]
    events = {e["kind"]: e for e in record["events"]}
    terminal = events.get("exchange_end", {}).get("payload", {}).get("timing", {})
    def point(kind, fallback=None):
        event = events.get(kind, {})
        mono = event.get("observed_mono_ns", event.get("mono_ns", terminal.get(fallback)))
        return TimePoint(run, mono, event.get("observed_utc_us")) if mono is not None else None
    agents = [s.get("value", "") for s in parsed.client_signals if s.get("name") == "user-agent"]
    client, version = record.get("client_hint") or "unknown", None
    for agent in agents:
        name, observed_version = wire_client(agent)
        if observed_version and client in ("unknown", name, "claude" if name == "claude_code" else name):
            client, version = name, observed_version
    arrivals = tuple((a["arrival_seq"], TimePoint(run, a["observed_mono_ns"]))
                     for a in record.get("arrivals", ()) if a["direction"] == "response")
    request_state = ((record.get("body") or {}).get("request") or {}).get("capture_state", "complete")
    return Step(parsed, client, version, None,
        identity("upstream", record["source_id"], record["line_id"], record["upstream_safe"]),
        record["request_target_safe"], record["day"],
        TimePoint(run, record["started_mono_ns"], record["started_utc_us"]),
        point("request_body_end", "request_finished_ns"), point("upstream_send_end", "upstream_send_end_ns"),
        point("response_headers", "response_headers_ns"), point("response_first_byte", "response_first_byte_ns"),
        point("exchange_end", "response_finished_ns"), arrivals, record["started_utc_us"],
        response_status(record, parsed.response.errors, parsed.coverage.state, parsed.coverage.reasons),
        record["capture_state"], request_state)


REQUEST_UNSUPPORTED = frozenset({"unsupported", "malformed"})
TOOL_EVIDENCE_LOST = frozenset({"tools_not_array", "invalid_tool_definition"})


def request_field_support(step):
    """Which request-side comparisons this step can still support.

    Unknown names keep their data and never block a comparison; only missing
    evidence does: an unread request body, interrupted request parsing, no
    request object, dropped tool definitions, or non-text parts inside the
    system payload. Response-side gaps never block request comparisons.
    """
    unsupported = {"system": True, "tools": True, "parameters": True}
    parsed = step.parsed
    if parsed.coverage.state in REQUEST_UNSUPPORTED or step.request_capture_state != "complete" \
            or any(reason.startswith("request:") for reason in parsed.coverage.reasons):
        return unsupported
    reasons = {entry.reason_code for entry in parsed.unknowns if entry.source_ref.direction == "request"}
    if "request_not_object" in reasons:
        return unsupported
    wanted = set(parsed.request.instructions)
    system_parts = [part for box, part in parts_in(parsed, "request") if box.container_id in wanted]
    return {"system": any(part.kind != "text" for part in system_parts) or (bool(wanted) and not system_parts),
            "tools": bool(reasons & TOOL_EVIDENCE_LOST), "parameters": False}


def changes(step, predecessor, reader):
    unknown = {"state": "unknown", "changed_names": [], "compared_step_id": None}
    parts = [p for _, p in parts_in(step.parsed, "response") if p.kind == "reasoning"]
    visible = [p.payload.get("content") for p in parts if p.payload.get("visibility") == "plain"]
    refs = [ref for ref in visible if isinstance(ref, ContentRef)]
    # A signature alone does not prove absence of private reasoning plaintext.
    plain = sum(ref.unicode_chars for ref in refs) if refs and all(ref.unicode_chars is not None for ref in refs) else None
    result = {"fields": "changes", "step_id": step.step_id, "capture_state": step.capture_state,
        "parse_state": step.parsed.coverage.state, "reasoning_presence": "present" if parts else
        "absent" if step.parsed.coverage.state == "complete" else "unknown", "reasoning_plain_chars": plain,
        "system_change": "unknown", "tools_change": "unknown", "parameter_changes": unknown, "compared_step_id": None}
    if predecessor is None:
        return result
    # Compare each field only where both sides still hold its evidence; a
    # partial parse must not blank the whole row into unknowns.
    support = request_field_support(step)
    base = request_field_support(predecessor)
    def comparable(name):
        return not support[name] and not base[name]
    def tool_spec(parsed):
        # The original JSON also covers namespace metadata and flags such as strict.
        originals = [p.payload["content"].content_hash for p in parsed.parts if p.kind == "tool_definition"]
        return originals, [(t.name, t.namespace, read_text(t.description_ref, reader), read_text(t.schema_ref, reader))
                           for t in parsed.request.tools]
    compared = False
    if comparable("system"):
        systems = [[text for text, _ in system_texts(s.parsed, reader)] for s in (predecessor, step)]
        result["system_change"] = "same" if systems[0] == systems[1] else "changed"
        compared = True
    if comparable("tools"):
        result["tools_change"] = "same" if tool_spec(predecessor.parsed) == tool_spec(step.parsed) else "changed"
        compared = True
    if comparable("parameters"):
        first, second = parameters(predecessor.parsed, reader), parameters(step.parsed, reader)
        names = sorted(name for name in first.keys() | second.keys()
                       if name not in first or name not in second or first[name] != second[name])
        result["parameter_changes"] = {"state": "changed" if names else "same", "changed_names": names,
                                       "compared_step_id": predecessor.step_id}
        compared = True
    if compared:
        result["compared_step_id"] = predecessor.step_id
    return result


def result_order(result):
    seen = result["first_seen"] or {}
    return seen.get("utc_us") or 0, seen.get("mono_ns") or 0, result["occurrence_id"]


def tool_group_entry(item, duplicates):
    groups = item.get("tool_groups")
    if groups is None:
        results, history = item["results"], item["history_only"]
    else:
        history = groups["history_only"]
        results = ({"paired_tool_call_ids": [cid], "occurrence_id": oid, "duplicate_of": duplicate,
                    "error_marker": error, "content_ref": {"utf8_bytes": size}, "first_seen": groups["first_seen"],
                    "pairing_state": "paired", "candidate_tool_call_ids": []}
                   for cid, oid, duplicate, error, size in groups["paired"])
    return {"calls": [{k: c.get(k) for k in ("tool_call_id", "name", "namespace", "state")} for c in item["calls"]],
            "results": list(grouped_results(results, duplicates)), "history_only": history}


def grouped_results(results, duplicates):
    """Fold confirmed repeats within one filtered batch, only for tool totals."""
    for result in results:
        paired = result["paired_tool_call_ids"]
        key = None
        if result["duplicate_of"] is not None and result["pairing_state"] == "paired" and len(paired) == 1:
            key = paired[0], result["duplicate_of"], result["error_marker"]
            prior = duplicates.get(key)
            if prior is not None:
                prior["occurrences"] = prior.get("occurrences", 1) + 1
                # The original can be outside the scope. Keep the first visible
                # occurrence for the per-call size, even in a reverse scan.
                if result_order(result) < result_order(prior):
                    prior.update(first_seen=result["first_seen"], occurrence_id=result["occurrence_id"])
                continue
        item = {k: result[k] for k in ("occurrence_id", "first_seen", "duplicate_of", "paired_tool_call_ids",
                                      "pairing_state", "candidate_tool_call_ids", "error_marker")}
        item["content_ref"] = {"utf8_bytes": result["content_ref"]["utf8_bytes"]}
        if key is not None:
            duplicates[key] = item
        yield item


def summary_membership(row, timeline):
    """Parent ReadService.project can call this on its frozen timeline entity."""
    if timeline is None:
        return row
    member, turn = timeline["membership"], timeline["turn"]
    thread = timeline.get("thread") or {}
    return row | {"membership": "computed", "client_session_id": member["client_session_id"],
        "session_id": member["session_id"], "actor_id": member["actor_id"],
        "thread_id": thread.get("thread_id"), "thread_identity_state": thread.get("identity_state"),
        "turn_id": turn["turn_id"] if turn else None, "client": timeline["client"],
        "preview": timeline.get("input_preview"),
        "kind": timeline["classification"]["kind"],
        "changes": {"parameters": timeline["changes"]["parameter_changes"]}}


TIMING_COLUMNS = ["step_id", "capture_state", "parse_state", "first_content_ms", "reasoning_span_ms",
                  "text_span_ms", "communication_total_ms", "tool_result_return_gaps_ms", "missing_reason_codes"]

CHANGES_COLUMNS = ["step_id", "capture_state", "parse_state", "reasoning_presence", "reasoning_plain_chars",
                   "system_change", "tools_change", "parameter_state", "changed_names", "compared_step_id"]


def changes_table(items):
    """Page-local dictionaries share identities and states without losing unknowns."""
    states, identities, rows = [], [], []
    def code(values, value):
        if value is None:
            return None
        if value not in values:
            values.append(value)
        return values.index(value)
    for item in items:
        parameters = item["parameter_changes"]
        rows.append([code(identities, item["step_id"]), code(states, item["capture_state"]),
            code(states, item["parse_state"]), code(states, item["reasoning_presence"]), item["reasoning_plain_chars"],
            code(states, item["system_change"]), code(states, item["tools_change"]), code(states, parameters["state"]),
            parameters["changed_names"], code(identities, item["compared_step_id"])])
    return {"fields":"changes", "columns":CHANGES_COLUMNS, "rows":rows,
            "dictionaries":{"states":states, "step_ids":identities}}


def timing_table(items):
    """items=(step summary, frozen timeline entity, result-gap value list)."""
    states, reasons, rows = [], [], []
    def code(values, value):
        if value not in values:
            values.append(value)
        return values.index(value)
    for row, item, gaps in items:
        timing = item["timing"]
        first = [timing[name]["value_ms"] for name in ("first_text", "first_reasoning", "first_tool_call") if timing[name]["value_ms"] is not None]
        missing = [value["missing_reason"] for value in timing.values() if value["value_ms"] is None and value["missing_reason"]]
        rows.append([row["step_id"], code(states, row["capture_state"]), code(states, row["parse_state"]),
            min(first) if first else None, timing["reasoning_span"]["value_ms"], timing["text_span"]["value_ms"],
            timing["communication_total"]["value_ms"], list(gaps), [code(reasons, value) for value in sorted(set(missing))]])
    return {"fields": "timing", "columns": TIMING_COLUMNS, "rows": rows,
            "dictionaries": {"states": states, "missing_reasons": reasons}}


def graph_page(items, selected, *, total):
    visible = {item["step_id"] for item in selected}
    lanes = {item["lane"]["lane_id"]: item["lane"] for item in selected}
    objects = visible | set(lanes) | {lane["session_id"] for lane in lanes.values() if lane["session_id"]}
    edges = {edge["relation_id"]: edge for item in selected for edge in item["edges"]}
    external = {}
    for edge in edges.values():
        for end in (edge["from_ref"], edge["to_ref"]):
            if end["id"] not in objects:
                external[end["type"], end["id"]] = {"object_ref": end, "locate": end}
    group_ids = {group["group_id"] for item in selected for group in item["groups"]}
    groups = {}
    for item in items:
        for group in item["groups"]:
            key = group["group_id"]
            if key not in group_ids:
                continue
            if key not in groups:
                groups[key] = group | {"step_ids": []}
            groups[key]["step_ids"].append(item["step_id"])
    allowed = {item["step_id"]: item for item in items}
    groups = {key: group | {"step_ids": [sid for sid in group["step_ids"] if sid in visible],
        "summary": {"step_count": sum(sid in allowed for sid in group["step_ids"]),
            "errors": sum(allowed[sid]["node"]["status"] in {"upstream_error", "network_error"} for sid in group["step_ids"] if sid in allowed),
            "uncertain": sum(allowed[sid]["membership"]["confidence"] != "reported" for sid in group["step_ids"] if sid in allowed)}}
        for key, group in groups.items()}
    return {"lanes": list(lanes.values()), "nodes": [item["node"] for item in selected],
        "edges": list(edges.values()), "groups": list(groups.values()), "external_refs": list(external.values()),
        "coverage": {"total_steps": total, "shown_steps": len(selected)}}


UNRESOLVED_STEP_SAMPLE = 16


def session_executor_alias(member):
    """Only one original identity signal can make session and actor aliases.

    OpenCode reports a child session as its executor. Claude's actors instead
    share a session, so co-membership alone must never resolve their triggers.
    """
    if not member.get("session_id") or not member.get("actor_id"):
        return False
    evidence = member.get("evidence", ())
    sessions = [item["source_refs"] for item in evidence
                if item["rule_id"] == "reported_session" and item.get("source_refs")]
    return any(item.get("source_refs") in sessions for item in evidence
               if item["rule_id"] == "reported_actor" and item.get("source_refs"))


def subagent_relations(entries):
    """Reported parents are not tool triggers; absent evidence stays unresolved."""
    edges = {edge["relation_id"]: edge for entry in entries for edge in entry["timeline"]["edges"]
             if edge["type"] in RELATION_TYPES}
    triggers = {(edge["to_ref"]["type"], edge["to_ref"]["id"]) for edge in edges.values()
                if edge["type"] == "trigger" and edge["state"] == "accepted"}
    parents = {(edge["type"], edge["to_ref"]["type"], edge["to_ref"]["id"])
               for edge in edges.values()
               if edge["type"] in {"parent_session", "parent_executor"} and edge["state"] == "accepted"}
    subjects, unknown_requests = {}, {}
    for entry in entries:
        item = entry["timeline"]
        if item["classification"]["kind"] == "subagent":
            member = item["membership"]
            if not member["actor_id"]:
                # This is a group of observed requests, never a guessed actor.
                unknown_requests.setdefault(member["session_id"], {})[item["step_id"]] = None
            else:
                kind, value = "executor", member["actor_id"]
                if session_executor_alias(member):
                    executor = (kind, value)
                    kind, value = "session", member["session_id"]
                    if executor in triggers:
                        triggers.add((kind, value))
                subjects[(kind, value)] = {"type": kind, "id": value}
    for edge in edges.values():
        if edge["type"] != "trigger":
            target = edge["to_ref"]
            subjects[(target["type"], target["id"])] = target
    rows = [{"kind": "relation", "relation": edge} for edge in edges.values()]
    for key, value in subjects.items():
        if key in triggers:
            continue
        parent_type = "parent_executor" if value["type"] == "executor" else "parent_session"
        missing = ([] if (parent_type, *key) in parents else [parent_type]) + ["trigger"]
        rows.append({"kind": "unresolved", "object_ref": value, "reason": "trigger_not_recorded",
                     "missing_relations": missing})
    for session, step_ids in unknown_requests.items():
        rows.append({"kind": "unresolved_requests", "session_id": session,
            "request_kind": "subagent", "actor_id": None, "agent_count": None,
            "reason": "executor_identity_missing", "step_count": len(step_ids),
            "step_refs": [{"type": "step", "id": sid} for sid in islice(step_ids, UNRESOLVED_STEP_SAMPLE)],
            "step_refs_truncated": len(step_ids) > UNRESOLVED_STEP_SAMPLE})
    return rows
