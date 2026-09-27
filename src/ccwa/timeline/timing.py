# feature_ids: SEQ-04
"""Observed communication timing, never model thinking or tool execution time."""
from ccwa.timeline.content import parts_in
from ccwa.timeline.types import Timing, TimingValue


def difference(start, end, basis, refs=(), *, gap=False):
    if gap:
        return TimingValue(None, basis, "unavailable", "raw_gap", tuple(refs))
    if start is None or end is None or start.mono_ns is None or end.mono_ns is None:
        return TimingValue(None, basis, "unavailable", "missing_timestamp", tuple(refs))
    if start.run_id != end.run_id:
        return TimingValue(None, basis, "unavailable", "incomparable_runs", tuple(refs))
    delta = end.mono_ns - start.mono_ns
    if delta < 0:
        return TimingValue(None, basis, "unavailable", "negative_interval", tuple(refs))
    return TimingValue(delta / 1_000_000, basis, "exact", source_refs=tuple(refs))


def material_refs(part):
    names = {"arguments"} if part.kind == "tool_call" else {"content"}
    if part.kind == "reasoning" and part.payload.get("visibility") == "signature":
        names = {"signature_ref"}
    refs = [r for r in part.source_refs if r.content_field in names and (r.semantic_bytes or 0) > 0]
    updates = [r for r in refs if r.operation in {"append", "replace"}]
    # done snapshots verify/replace semantics; they aren't another text arrival.
    return tuple(updates if updates else refs[:1])


def ready_at(step, part):
    if not part.payload.get("complete"):
        return None
    arrival = dict(step.arrivals)
    refs = [r for r in part.source_refs if r.operation == "finalize" and r.ready_arrival_seq is not None]
    if not refs:
        return None
    return arrival.get(max(r.ready_arrival_seq for r in refs))


def measure(step):
    arrivals = dict(step.arrivals)
    gap = step.capture_state in {"partial", "unreadable", "missing"} or any("raw_gap" in r for r in step.parsed.coverage.reasons)
    gathered = {"text": [], "reasoning": [], "tool_call": []}
    for _, part in parts_in(step.parsed, "response"):
        if part.kind in gathered:
            gathered[part.kind].extend(material_refs(part))

    def metric(kind, span=False):
        refs = gathered[kind]
        if not refs:
            return TimingValue(None, kind + ("_arrival_span" if span else "_first_decoded"), "unavailable", "content_not_observed")
        if any(ref.ready_arrival_seq not in arrivals for ref in refs):
            return TimingValue(None, kind + "_decoded_arrival", "unavailable", "missing_arrival", tuple(refs))
        points = [arrivals[ref.ready_arrival_seq] for ref in refs]
        if any(point.mono_ns is None for point in points) or len({point.run_id for point in points}) != 1:
            return TimingValue(None, kind + "_decoded_arrival", "unavailable", "incomparable_runs", tuple(refs))
        first, last = min(points, key=lambda p: p.mono_ns), max(points, key=lambda p: p.mono_ns)
        return difference(first if span else step.upstream_sent, last if span else first,
                          kind + ("_arrival_span" if span else "_first_decoded"), refs, gap=gap)

    return Timing(difference(step.started, step.request_complete, "request_received_duration"),
                  difference(step.upstream_sent, step.response_headers, "response_header_wait"),
                  difference(step.upstream_sent, step.response_first_byte, "response_body_first_byte", gap=gap),
                  metric("text"), metric("reasoning"), metric("tool_call"), metric("text", True), metric("reasoning", True),
                  difference(step.started, step.ended, "observed_communication_duration"))


def result_return_gap(call, occurrence):
    return difference(call.parameters_ready_at, occurrence.first_seen, "result_request_seen_minus_parameters_complete")


def aggregate(values):
    all_values = list(values)
    present = [item.value_ms for item in all_values if item.value_ms is not None]
    return {"sum_ms": sum(present) if present else None,
            "mean_ms": sum(present) / len(present) if present else None,
            "participating": len(present), "skipped": len(all_values) - len(present)}


def turn_timing(steps, timings):
    starts = [step.started for step in steps if step.started is not None]
    ends = [step.ended for step in steps if step.ended is not None]
    if starts and ends and all(p.mono_ns is not None for p in starts + ends) and len({p.run_id for p in starts + ends}) == 1:
        observed = difference(min(starts, key=lambda p: p.mono_ns), max(ends, key=lambda p: p.mono_ns), "turn_observed_span")
        if len(starts) != len(steps) or len(ends) != len(steps):
            from dataclasses import replace
            observed = replace(observed, quality="partial", missing_reason="missing_step_boundaries")
    else:
        observed = TimingValue(None, "turn_observed_span", "unavailable", "incomparable_or_missing_boundaries")
    return {"observed_span": observed, "communication_sum": aggregate(timings[s.step_id].communication_total for s in steps)}
