# feature_ids: TOOL-04
"""Header-extension associations are evidence counts, never causal attribution."""
import hashlib

ASSOCIATION_VERSION = "header-unknown-association-1"


def observe_headers(batch, state, record, parsed):
    # Exclude the header's own unknown marker from the outcome; otherwise a new
    # beta token would mechanically correlate with itself.
    outcome = bool(parsed and any(entry["kind"] != "header_extension" for entry in parsed["unknowns"]))
    summary = state["summary"]
    summary["association_steps"] = summary.get("association_steps", 0)+1
    summary["association_unknown_steps"] = summary.get("association_unknown_steps", 0)+outcome
    seen = set()
    for header in record["headers"].get("request", []):
        name = header["name"].lower()
        if name not in {"anthropic-beta", "openai-beta"}:
            continue
        for raw in header["value_safe"].split(","):
            value = raw.strip()
            if not value or (name, value) in seen:
                continue
            seen.add((name, value))
            key = hashlib.sha256((name+"\0"+value).encode()).hexdigest()
            row = batch.get("correlations", key) or {"header": name, "value": value, "with_header": 0, "with_header_unknown": 0}
            row["with_header"] += 1
            row["with_header_unknown"] += outcome
            batch.put("correlations", key, row)


def association(row, summary):
    total, unknown = summary["association_steps"], summary["association_unknown_steps"]
    sample = row["with_header"]
    numerator = row["with_header_unknown"]
    enough = total >= 20 and sample >= 5 and total-sample >= 5
    return row | {"kind": "header_association", "version": ASSOCIATION_VERSION,
        "outcome_basis": "non_header_unknown_per_step", "interpretation": "association_only",
        "numerator": numerator, "denominator": sample, "baseline_numerator": unknown, "baseline_denominator": total,
        "lift": (numerator/sample)/(unknown/total) if enough and unknown and sample else None,
        "state": "computed" if enough else "insufficient_sample"}
