# feature_ids: TOOL-04, TOOL-05, TOOL-07, NFR-11
"""Disk-backed grouping; no all-scope group or parameter-value dictionary."""
import hashlib
from urllib.parse import urlencode

from ccwa.analysis.errors import gateway, NORMALIZATION_VERSION
from ccwa.analysis.normalization import Reader, normalized_chunks
from ccwa.analysis.stats import empty_counts, add, USAGE
from ccwa.query.cursors import canonical
from ccwa.store.search import SearchIndex

CATEGORIES = ("unknown_field", "unknown_event", "unknown_block", "unknown_dialect", "recognized_unrendered",
              "decode_failed", "parser_budget", "capture_gap", "corrupt_raw")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def statistics(batch, state, row, options):
    dimensions = options["group_by"]
    summary = state["summary"]
    if not summary:
        summary.update(totals=empty_counts(), dimensions=dimensions, missing_counts={key: 0 for key in dimensions})
    values = {}
    for name in dimensions:
        value = row.get(name)
        if name == "usage":
            usage = row["usage"]
            value = "complete" if usage.get("input_total") is not None and usage.get("output") is not None else (
                "partial" if any(usage.get(key) is not None for key in USAGE) else "missing")
        if value is None:
            summary["missing_counts"][name] += 1
        values[name] = value
    key = digest(values)
    group = batch.get("items", key) or {"values": values, **empty_counts()}
    add(group, row)
    add(summary["totals"], row)
    summary["denominators"] = {name: summary["totals"]["usage"][name]["known"] for name in USAGE}
    batch.put("items", key, group)


def samples(batch, group, row, detail):
    series = "detail/"+group["group_id"]
    if batch.unique(series, "sample/"+row["step_id"], {"kind": "sample", **detail}):
        target = group.setdefault("sample_step_ids", [])
        if len(target) < 5:
            target.append(row["step_id"])
    if row["session_id"] and batch.unique(series, "session/"+row["session_id"],
                                         {"kind": "session", "session_id": row["session_id"]}):
        target = group.setdefault("session_ids", [])
        if len(target) < 5:
            target.append(row["session_id"])


def parameter_value(service, value, step_id, context):
    """Group by value identity, not by the step-specific address of its text."""
    if isinstance(value, dict):
        if {"read_ref", "content_hash", "utf8_bytes"} <= value.keys():
            identity = {"content_hash": value["content_hash"], "utf8_bytes": value["utf8_bytes"]}
            return identity, identity | {"read_link": service.reads.timeline.part_link(step_id, value, context["snapshot_id"])}
        pairs = {key: parameter_value(service, item, step_id, context) for key, item in value.items()}
        return {key: pair[0] for key, pair in pairs.items()}, {key: pair[1] for key, pair in pairs.items()}
    if isinstance(value, list):
        pairs = [parameter_value(service, item, step_id, context) for item in value]
        return [pair[0] for pair in pairs], [pair[1] for pair in pairs]
    return value, value


def error_groups(service, batch, state, row, record, parsed, day, root, context, check):
    errors = parsed.get("response", {}).get("errors") or parsed.get("errors", [])
    category = "http" if (record.get("status_code") or 0) >= 400 else "protocol"
    if row["status"] == "network_error":
        errors = [{"message_ref": None, "code": record["transport_end"], "source_ref": None}]+errors
    if not errors and category == "http":
        errors = [{"message_ref": None, "code": "HTTP "+str(record["status_code"]), "source_ref": None}]
    for error in errors:
        check()
        ref = error["message_ref"]
        actual_category = "network" if ref is None and row["status"] == "network_error" else category
        batch.clear_text("error_input")
        offset, raw_hash, preview = 0, hashlib.sha256(), ""
        chunks = SearchIndex(service.derived).chunks(day, root, ref["read_ref"]) if ref else [error["code"] or "unknown"]
        for text in chunks:
            check()
            raw_hash.update(text.encode())
            if len(preview) < 256:
                preview += text[:256-len(preview)]
            batch.text("error_input", offset, text)
            offset += len(text)
        display = hashlib.sha256()
        for text in normalized_chunks(Reader(lambda start, length: batch.texts("error_input", start, length), offset, check), kind="error"):
            display.update(text.encode())
        local = gateway(row["upstream"])
        key = "err_"+digest([actual_category, record.get("status_code"), raw_hash.hexdigest(), local])[:32]
        group = batch.get("items", key) or {"group_id": key, "category": actual_category,
            "http_status": record.get("status_code"), "raw_fingerprint": raw_hash.hexdigest(),
            "display_fingerprint": display.hexdigest(), "normalization_version": NORMALIZATION_VERSION,
            "gateway_host": local, "count": 0, "first_seen": row["started_at"], "last_seen": row["started_at"],
            "session_ids": [], "sample_step_ids": [], "request_kinds": {}, "parameter_distribution": [],
            "raw_message": preview, "raw_message_truncated": offset > len(preview),
            "raw_message_link": service.reads.timeline.part_link(row["step_id"], ref, context["snapshot_id"]) if ref else None}
        group["count"] += 1
        group["first_seen"] = min(group["first_seen"], row["started_at"])
        group["last_seen"] = max(group["last_seen"], row["started_at"])
        group["request_kinds"][row["kind"]] = group["request_kinds"].get(row["kind"], 0)+1
        samples(batch, group, row, {"step_id": row["step_id"], "source_ref": error["source_ref"]})
        for parameter in parsed.get("request", {}).get("parameters", []):
            name = parameter["path"]
            identity_value, value = parameter_value(service, parameter["value"], row["step_id"], context)
            identity = digest([name, identity_value])
            series = "detail/"+key
            entry = batch.get(series, "parameter/"+identity) or {"kind": "parameter", "path": name, "value": value, "count": 0}
            entry["count"] += 1
            batch.put(series, "parameter/"+identity, entry)
            totals = batch.get("parameters/"+key, name) or {"present": 0, "distinct": 0}
            totals["present"] += 1
            totals["distinct"] += entry["count"] == 1
            batch.put("parameters/"+key, name, totals)
        batch.put("items", key, group)
    batch.clear_text("error_input")


def category_of(entry):
    if entry["handling"] == "recognized_not_rendered":
        return "recognized_unrendered"
    reason = entry["reason_code"]
    if "decode" in reason or "encoding" in reason:
        return "decode_failed"
    if "budget" in reason or "limit" in reason:
        return "parser_budget"
    if reason in {"unsupported_protocol", "unknown_beta_feature"} or entry["kind"] in {"dialect", "header_extension"}:
        return "unknown_dialect"
    return {"event": "unknown_event", "content": "unknown_block"}.get(entry["kind"], "unknown_field")


def unknown_groups(batch, state, row, record, parsed, options, context):
    entries = list(parsed["unknowns"]) if parsed else []
    gaps = []
    if row["capture_state"] == "partial":
        gaps.append(("capture_gap", "partial_capture"))
    for failure in record.get("analysis_raw_failures", ()):
        gaps.append(("corrupt_raw" if failure["code"] == "integrity_failed" else "capture_gap",
                     failure["code"]+":"+failure["direction"]))
    if parsed:
        for reason in parsed["coverage"]["reasons"]:
            if "limit" in reason or "budget" in reason:
                gaps.append(("parser_budget", reason))
            elif "decode" in reason or "encoding" in reason or "compressed" in reason:
                gaps.append(("decode_failed", reason))
    for category, reason in gaps:
        entries.append({"kind": category, "protocol_path": "", "handling": "unavailable", "reason_code": reason,
            "responsibility": "undetermined", "source_ref": None, "preview": "", "preview_truncated": False, "event_type": None})
    for entry in entries:
        category = entry["kind"] if entry["kind"] in CATEGORIES else category_of(entry)
        if options.get("category") and options["category"] != category:
            continue
        identity = [category, entry["protocol_path"], row["provider"], row["client"], entry["handling"],
                    entry["responsibility"], entry.get("event_type"), entry["reason_code"]]
        key = "unk_"+digest(identity)[:32]
        group = batch.get("items", key) or {"group_id": key, "category": category,
            "protocol_path": entry["protocol_path"], "provider": row["provider"], "client": row["client"],
            "handling": entry["handling"], "responsibility": entry["responsibility"],
            "evidence_rule": entry["reason_code"] if entry["responsibility"] != "undetermined" else None,
            "event_type": entry.get("event_type"), "reason_code": entry["reason_code"], "occurrences": 0,
            "affected_steps": 0, "first_seen": row["started_at"], "last_seen": row["started_at"], "samples": []}
        group["occurrences"] += 1
        group["first_seen"] = min(group["first_seen"], row["started_at"])
        group["last_seen"] = max(group["last_seen"], row["started_at"])
        if batch.unique("affected/"+key, row["step_id"], {}):
            group["affected_steps"] += 1
        sample = {"step_id": row["step_id"], "source_ref": entry["source_ref"], "preview": entry["preview"],
            "preview_truncated": entry["preview_truncated"], "raw_link": "/api/steps/"+row["step_id"]+"/raw?"+urlencode({
                "direction": (entry["source_ref"] or {}).get("direction", entry["reason_code"].rsplit(":", 1)[-1]
                    if entry["reason_code"].rsplit(":", 1)[-1] in {"request", "response"} else "response"),
                "snapshot_id": context["snapshot_id"]})}
        sample_key = digest(sample)
        if batch.unique("detail/"+key, sample_key, {"kind": "sample", **sample}) and len(group["samples"]) < 5:
            group["samples"].append(sample)
        batch.put("items", key, group)
