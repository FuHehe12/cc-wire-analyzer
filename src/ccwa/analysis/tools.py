# feature_ids: TOOL-01, SEQ-04
"""Tool aggregates keep response calls, history and repeated results separate."""
from collections import defaultdict
from ccwa.protocol.types import freeze
from ccwa.timeline.timing import result_return_gap


def aggregate(pairing, *, hidden_call_ids=()):
    by_name = defaultdict(list)
    results = {r.occurrence_id: r for r in pairing.results}
    hidden = set(hidden_call_ids)
    for call in pairing.calls:
        by_name[call.name, call.namespace].append(call)
    groups = []
    for (name, namespace), calls in sorted(by_name.items(), key=lambda item: tuple(v or "" for v in item[0])):
        paired = [results[rid] for call in calls for rid in call.result_occurrences]
        groups.append(freeze({"name": name, "namespace": namespace, "call_count": len(calls),
                              "visible_call_count": sum(c.tool_call_id not in hidden for c in calls),
                              "result_occurrence_count": len(paired), "reported_error_count": sum(r.error_marker == "reported_error" for r in paired),
                              "pending_count": sum(c.state == "pending" for c in calls),
                              "denominator": "all_response_call_occurrences"}))
    return freeze({"groups": tuple(groups), "total_calls": len(pairing.calls),
                   "total_result_occurrences": len(pairing.results), "history_only_count": len(pairing.history_only),
                   "ambiguous_result_count": sum(r.pairing_state == "ambiguous" for r in pairing.results)})


def get_call(call_id, pairing):
    call = next((c for c in pairing.calls if c.tool_call_id == call_id), None)
    if call is None:
        return None
    results = tuple(r for r in pairing.results if r.occurrence_id in call.result_occurrences)
    return freeze({"call": call, "results": results,
                   "result_return_gaps": tuple(result_return_gap(call, result) for result in results),
                   "observed_only": True})
