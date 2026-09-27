"""C1/C2 call occurrence semantics and independently calculated arrival times."""
from dataclasses import replace
import pytest

from ccwa.analysis.tools import aggregate, get_call
from ccwa.timeline.service import rebuild
from ccwa.timeline.timing import measure, difference, turn_timing, aggregate as aggregate_time
from ccwa.timeline.types import TimePoint, Relation, ObjectRef, Evidence
from ccwa.timeline.graph import check_relations, project
from ccwa.protocol.service import parse_exchange
from ccwa.protocol.types import WireChunk
from support.protocol_samples import complete_body, stream_frames
from test_protocol import exchange
from test_timeline import make_step, cc_headers


def tool_response(call_id="a"):
    return complete_body("messages") | {"content": [{"type": "tool_use", "id": call_id, "name": "read", "input": {"path": "a"}}], "stop_reason": "tool_use"}


def tool_history(value="result", call_id="a", error=None):
    result = {"type": "tool_result", "tool_use_id": call_id, "content": value}
    if error is not None:
        result["is_error"] = error
    return [{"role": "user", "content": "hello"},
            {"role": "assistant", "content": tool_response(call_id)["content"]},
            {"role": "user", "content": [result]}]


def test_call_count_not_history_count_repeated_late_distinct_results_and_hide_denominator():
    options = {"client": "claude", "version": "2.1.280", "headers": cc_headers("s", "actor")}
    first = make_step(1, response=tool_response(), **options)
    second = make_step(2, messages=tool_history(), **options)
    repeated = make_step(3, messages=tool_history(), **options)
    changed = make_step(4, messages=tool_history("different", error=True), **options)
    out = rebuild([first, second, repeated, changed])
    assert len(out.pairing.calls) == 1
    call = out.pairing.calls[0]
    assert len(call.result_occurrences) == 3
    assert call.state == "paired" and call.reasons == ("multiple_distinct_results",)
    assert len(out.pairing.results) == 3
    assert out.pairing.results[1].duplicate_of == out.pairing.results[0].occurrence_id
    assert out.pairing.results[2].duplicate_of is None
    counts = aggregate(out.pairing, hidden_call_ids=(call.tool_call_id,))
    assert counts["total_calls"] == 1
    assert counts["groups"][0]["visible_call_count"] == 0
    detail = get_call(call.tool_call_id, out.pairing)
    assert detail["result_return_gaps"][0].value_ms == 920
    assert detail["observed_only"] is True


def test_two_actors_reuse_id_unknown_result_executor_is_ambiguous():
    first = make_step(1, response=tool_response(), client="claude", version="2.1.280", headers=cc_headers("s", "actor-a"))
    second = make_step(2, response=tool_response(), client="claude", version="2.1.280", headers=cc_headers("s", "actor-b"))
    result = make_step(3, messages=tool_history(), client="claude", version="2.1.280", headers=cc_headers("s"))
    out = rebuild([first, second, result])
    occurrence = out.pairing.results[0]
    assert occurrence.pairing_state == "ambiguous"
    assert len(occurrence.candidate_tool_call_ids) == 2
    assert occurrence.paired_tool_call_ids == ()
    assert all(call.state == "pending" for call in out.pairing.calls)


def test_result_actor_identifies_only_matching_call():
    options = {"client": "claude", "version": "2.1.280"}
    first = make_step(1, response=tool_response(), headers=cc_headers("s", "actor-a"), **options)
    second = make_step(2, response=tool_response(), headers=cc_headers("s", "actor-b"), **options)
    result = make_step(3, messages=tool_history(), headers=cc_headers("s", "actor-b"), **options)
    out = rebuild([first, second, result])
    assert out.pairing.results[0].pairing_state == "paired"
    assert out.pairing.calls[0].state == "pending" and out.pairing.calls[1].state == "paired"


def test_history_only_and_missing_id_never_invent_response_calls():
    history = make_step(1, messages=tool_history())
    out = rebuild([history])
    assert out.pairing.calls == ()
    assert len(out.pairing.history_only) == 1
    assert out.pairing.results[0].pairing_state == "history_only"
    no_id = make_step(2, messages=tool_history(call_id=None))
    out = rebuild([no_id])
    assert out.pairing.results[0].pairing_state == "unmatched"


def test_server_tools_pair_only_within_response():
    response = tool_response() | {"content": [
        {"type": "server_tool_use", "id": "s", "name": "web_search", "input": {"query": "q"}},
        {"type": "web_search_tool_result", "tool_use_id": "s", "content": "reported response"}]}
    out = rebuild([make_step(1, response=response)])
    assert out.pairing.calls[0].execution == "server"
    assert out.pairing.calls[0].state == "paired"


def test_protocol_call_id_missing_result_stays_pending_not_failure():
    out = rebuild([make_step(1, response=tool_response())])
    assert out.pairing.calls[0].state == "pending"
    assert aggregate(out.pairing)["groups"][0]["reported_error_count"] == 0


def point(ms, run="r"):
    return TimePoint(run, int(ms * 1_000_000), int(ms * 1000))


def test_stream_timing_ignores_empty_start_and_done_snapshot():
    frames = stream_frames("responses")
    offset = 0
    chunks = []
    for i, data in enumerate(frames):
        chunks.append(WireChunk(data, offset, i + 10))
        offset += len(data)
    ex = replace(exchange("responses", stream=True), response=tuple(chunks))
    parsed = parse_exchange(ex)
    base = make_step(1)
    step = replace(base, parsed=parsed, started=point(0), request_complete=point(10), upstream_sent=point(20),
                   response_headers=point(40), response_first_byte=point(50), ended=point(200),
                   arrivals=tuple((i + 10, point(50 + i * 10)) for i in range(len(frames))))
    measured = measure(step)
    assert measured.upload.value_ms == 10
    assert measured.response_headers.value_ms == 20
    assert measured.first_byte.value_ms == 30
    assert measured.first_text.value_ms == 60  # text delta at frame 3 -> 80ms
    assert measured.text_span.value_ms == 0  # done frames are confirmations
    assert measured.communication_total.value_ms == 200
    assert measured.first_reasoning.value_ms is None


@pytest.mark.parametrize("start,end,reason", [(None, point(1), "missing_timestamp"),
    (point(2), point(1), "negative_interval"), (point(1, "a"), point(2, "b"), "incomparable_runs")])
def test_timing_missing_negative_cross_run_are_null(start, end, reason):
    measured = difference(start, end, "test")
    assert measured.value_ms is None and measured.missing_reason == reason


def test_300_steps_timing_table_and_overlapping_turn_sum_are_distinct():
    steps = [make_step(i) for i in range(1, 301)]
    result = rebuild(steps)
    assert len(result.timings) == 300
    assert all(t.communication_total.value_ms == 100 for t in result.timings.values())
    assert aggregate_time(t.communication_total for t in result.timings.values())["sum_ms"] == 30000
    a, b = steps[:2]
    a = replace(a, started=point(0), ended=point(100))
    b = replace(b, started=point(50), ended=point(150))
    metrics = {a.step_id: measure(a), b.step_id: measure(b)}
    both = turn_timing([a, b], metrics)
    assert both["observed_span"].value_ms == 150
    assert both["communication_sum"]["sum_ms"] == 200


def test_cycle_is_conflict_and_paginated_edge_keeps_external_target():
    a, b = make_step(1), make_step(2)
    edge1 = Relation("r1", "context", ObjectRef("step", a.step_id), ObjectRef("step", b.step_id), "inferred", (Evidence("test"),))
    edge2 = replace(edge1, relation_id="r2", from_ref=edge1.to_ref, to_ref=edge1.from_ref)
    assert all(r.state == "conflict" for r in check_relations((edge1, edge2)))
    result = rebuild([a, b])
    graph = project([a, b], result.memberships, result.classifications, (edge1,), (), (), visible_step_ids=(a.step_id,))
    assert len(graph["edges"]) == 1
    assert graph["external_refs"][0]["object_ref"]["id"] == b.step_id
    assert "x" not in graph["nodes"][0]  # backend never manufactures pixel layouts
