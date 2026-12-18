"""Synthetic Responses frames with the observed HTTP shape, no recorded bodies."""
from dataclasses import replace
import gzip

import pytest

from ccwa.protocol.service import parse_exchange
from ccwa.protocol.types import ParserLimits, WireChunk
from support.protocol_samples import event
from test_protocol import exchange, read, response_parts


def codex_frames(named=True):
    item = {"id": "item-1", "type": "custom_tool_call", "name": "exec", "call_id": "call-1",
            "metadata": {}, "internal_chat_message_metadata_passthrough": None, "input": ""}
    result = item | {"input": "text(37)", "status": "completed"}
    head = {"id": "response-1", "object": "response", "status": "in_progress", "output": []}
    usage = {"input_tokens": 91, "input_tokens_details": {"cached_tokens": 16}, "output_tokens": 42,
             "output_tokens_details": {"reasoning_tokens": 19}, "total_tokens": 133}
    reason = {"type": "reasoning", "summary": [{"type": "summary_text", "text": "synthetic summary"}],
              "encrypted_content": "synthetic-opaque"}
    output = [result, reason, {"type": "message", "role": "assistant", "phase": "final_answer",
                              "content": [{"type": "output_text", "text": "37", "logprobs": []}]}]
    frames = [
        {"type": "response.created", "response": head},
        {"type": "response.output_item.added", "output_index": 0, "item": item},
        {"type": "response.custom_tool_call_input.delta", "output_index": 0, "delta": "text("},
        {"type": "response.custom_tool_call_input.delta", "item_id": "item-1", "delta": "37)"},
        {"type": "response.custom_tool_call_input.done", "item_id": "item-1", "input": "text(37)"},
        {"type": "response.output_item.done", "output_index": 0, "item": result},
        {"type": "response.metadata", "response_id": "response-1", "metadata": {}},
        {"type": "response.completed", "response": head | {"status": "completed", "output": output,
            "usage": usage, "tool_usage": {}, "access_programs": [], "top_logprobs": 0}},
    ]
    return b"".join(event(f, f["type"] if named else None) for f in frames)


@pytest.mark.parametrize("named,compressed", [(True, False), (True, True), (False, False)])
def test_responses_without_mime_preserve_split_frames_usage_visibility_and_freeform_calls(named, compressed):
    data = codex_frames(named)
    headers = ()
    if compressed:
        data = gzip.compress(data, mtime=0)
        headers = (("content-encoding", "gzip"), ("content-type", "application/octet-stream"))
    wire = exchange("responses", stream=True, response=data)
    chunks = (WireChunk(data[i:i+3], i, i//3+1) for i in range(0, len(data), 3))
    out = parse_exchange(replace(wire, response=chunks, response_headers=headers))
    assert out.coverage.state == "complete", (out.coverage, out.unknowns)
    assert out.coverage.events_seen == out.coverage.events_parsed == 8
    assert out.response.termination.reason == "tool_call"
    usage = out.response.usage
    assert (usage.input, usage.cache_read, usage.output, usage.reasoning) == (75, 16, 42, 19)
    call, = response_parts(out, "tool_call")
    assert call.payload["call_id"] == "call-1" and call.payload["complete"]
    assert read(out, call.payload["arguments"]) == "text(37)"
    assert call.payload.get("argument_error") is None
    assert any(r.event_index is not None and r.raw_spans and r.ready_arrival_seq for r in call.source_refs)
    assert {p.payload["visibility"]: read(out, p.payload["content"]) for p in response_parts(out, "reasoning")} == {
        "summary": "synthetic summary", "encrypted": "synthetic-opaque"}
    assert [read(out, p.payload["content"]) for p in response_parts(out, "text")] == ["37"]


@pytest.mark.parametrize("change", [
    {"path": "/v1/chat/completions"}, {"status_code": 429}, {"response_headers": (("content-type", "application/json"),)},
    {"request": (WireChunk(b'{"input":"x","stream":false}'),)},
    {"response": (WireChunk(b'event: bogus.created\ndata: {"type":"response.completed"}\n\n'),)},
])
def test_missing_mime_needs_positive_responses_stream_evidence(change):
    wire = replace(exchange("responses", stream=True, response=codex_frames()), response_headers=())
    out = parse_exchange(replace(wire, **change))
    assert out.coverage.events_seen == 0 and out.response.usage.output is None


def test_responses_sniff_does_not_consume_plain_json_or_exceed_replay_budget():
    wire = replace(exchange("responses"), response_headers=())
    wire = replace(wire, request=(WireChunk(b'{"input":"x","stream":true}'),))
    parsed = parse_exchange(wire)
    assert parsed.coverage.state == "complete" and parsed.response.usage.output == 4
    wire = replace(wire, response=(WireChunk(codex_frames()),))
    assert not parse_exchange(wire, limits=ParserLimits(detect_prefix=4)).coverage.events_seen
    assert "response:decoded_budget_exceeded" in parse_exchange(wire, limits=ParserLimits(decoded_bytes=64)).coverage.reasons


def test_codex_text_event_metadata_does_not_hide_unrelated_extensions():
    item = {"type": "message", "role": "assistant", "content": [], "id": "m"}
    events = [
        {"type": "response.output_item.added", "output_index": 0, "item": item},
        {"type": "response.content_part.added", "output_index": 0, "content_index": 0,
         "part": {"type": "output_text", "text": ""}},
        {"type": "response.output_text.delta", "output_index": 0, "content_index": 0,
         "delta": "37", "logprobs": [], "safety_buffering": False, "unrelated": 1},
        {"type": "response.output_text.done", "output_index": 0, "content_index": 0,
         "text": "37", "logprobs": []},
        {"type": "response.completed", "response": {"object": "response", "status": "completed"}},
    ]
    wire = exchange("responses", stream=True, response=b"".join(event(e, e["type"]) for e in events))
    out = parse_exchange(replace(wire, response_headers=()))
    assert [u.protocol_path for u in out.unknowns] == ["/unrelated"]
    assert [read(out, p.payload["content"]) for p in response_parts(out, "text")] == ["37"]


def test_responses_additional_tool_namespace_and_history_retain_source_paths():
    history = [{"type": "additional_tools", "role": "developer", "id": "set-1", "tools": [
            {"type": "namespace", "name": "functions", "description": "local tools", "tools": [
                {"type": "custom", "name": "exec", "description": "calculate", "format": {"type": "text"}},
                {"type": "function", "name": "read", "parameters": {"type": "object"}, "strict": True}]}]},
        {"type": "custom_tool_call", "name": "exec", "call_id": "a", "input": "text(37)"},
        {"type": "custom_tool_call_output", "call_id": "a", "output": "37"}]
    body = {"input": history, "tools": [{"type": "function", "name": "base"}]}
    out = parse_exchange(exchange("responses", request=body))
    assert out.coverage.state == "complete", out.unknowns
    assert [(t.namespace, t.name) for t in out.request.tools] == [(None, "base"), ("functions", "exec"), ("functions", "read")]
    assert out.request.tools[1].source_ref.json_pointer == "/input/0/tools/0/tools/0"
    assert read(out, out.request.tools[1].description_ref) == "calculate"
    assert read(out, out.request.tools[2].schema_ref) == '{"type":"object"}'
    refs = [p for p in out.parts if p.kind == "tool_definition" and "definition_index" in p.payload]
    assert [p.payload["definition_index"] for p in refs] == [0, 1, 2]
    records = [p for p in out.parts if p.kind in ("tool_call", "tool_result")]
    assert [p.payload["call_id"] for p in records] == ["a", "a"]
    assert read(out, records[-1].payload["content"]) == "37"


def test_responses_malformed_namespace_and_new_events_stay_on_radar():
    body = {"input": [{"type": "additional_tools", "role": "developer", "tools": [
        {"type": "namespace", "name": "broken", "tools": {}}, {"type": "function", "name": "ok", "novel": True}]}]}
    extra = event({"type": "response.unknown", "sequence_number": 9})
    out = parse_exchange(exchange("responses", stream=True, request=body, response=codex_frames()+extra))
    assert [t.name for t in out.request.tools] == ["ok"]
    assert {"tools_not_array", "unknown_field", "unknown_event"} <= {u.reason_code for u in out.unknowns}
