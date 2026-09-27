"""B1 annotated synthetic protocol cases; no vendor calls or real recordings.

Shapes derive from docs/参考/三种协议对比.md (2026-09-26) and the A0
fixture. Expected values below are independent hand calculations.
"""
from dataclasses import replace
import json
import pytest

from ccwa.core.ids import ExchangeKey
from ccwa.protocol.service import parse_exchange
from ccwa.protocol.types import ExchangeInput, WireChunk, ParserLimits
from support.protocol_samples import PATHS, TEXT, encoded, request_body, complete_body, stream_frames, event

KEY = ExchangeKey("00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002")


def exchange(protocol="messages", *, request=None, response=None, stream=False, upstream="", **kwargs):
    request = request_body(protocol, stream=stream) if request is None else request
    if response is None:
        response = b"".join(stream_frames(protocol)) if stream else encoded(complete_body(protocol))
    if isinstance(response, dict):
        response = encoded(response)
    req = encoded(request)
    return ExchangeInput(KEY, (WireChunk(req, 0, 1),), (WireChunk(response, 0, 2),), PATHS[protocol],
                         response_headers=(("content-type", "text/event-stream" if stream else "application/json"),),
                         upstream=upstream, request_bytes=len(req), response_bytes=len(response), **kwargs)


def read(result, ref):
    return b"".join(result.content[ref.read_ref]).decode()


def response_parts(result, kind=None):
    ids = {pid for c in result.response.candidates for box in c.containers for pid in box.part_ids}
    return [p for p in result.parts if p.part_id in ids and (kind is None or p.kind == kind)]


@pytest.mark.parametrize("protocol", PATHS)
@pytest.mark.parametrize("stream", [False, True])
def test_six_paths(protocol, stream):
    result = parse_exchange(exchange(protocol, stream=stream))
    assert result.protocol == protocol
    assert result.coverage.state == "complete", (result.coverage, result.unknowns)
    assert [read(result, p.payload["content"]) for p in response_parts(result, "text")] == [TEXT]
    assert result.response.termination.reason == "normal"
    assert result.response.termination.terminal_event_seen
    assert result.response.usage.output == 4
    assert result.request.model == "synthetic-model"
    assert result.to_dict()["exchange_key"] == KEY.to_dict()
    assert "kind" not in result.to_dict()  # no competing timeline classifier


def test_request_history_all_system_positions_tools_media_and_parameters():
    request = {"model": "m", "max_tokens": 9, "system": "system", "nullable": None,
               "empty": "", "options": {"slash/key~": [1, {"a": False}]},
               "tools": [{"name": "read", "description": "desc", "input_schema": {"type": "object"}}],
               "messages": [{"role": "assistant", "content": [
                   {"type": "thinking", "thinking": "想", "signature": "sig"},
                   {"type": "tool_use", "id": "t0", "name": "read", "input": {"path": "a"}}]},
                 {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t0", "is_error": True,
                    "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "YQ=="}}]}]},
                 {"role": "system", "content": "trailing system"}]}
    result = parse_exchange(exchange(request=request))
    assert len(result.request.instructions) == 2
    assert len(result.request.tools) == 1
    params = {p.path: p for p in result.request.parameters}
    assert params["/nullable"].value is None and params["/empty"].value == ""
    assert json.loads(read(result, params["/options"].value["content"])) == request["options"]
    call = next(p for p in result.parts if p.kind == "tool_call")
    assert call.payload["parsed_arguments"] == {"path": "a"}
    assert call.payload["complete"] and call.payload["call_id"] == "t0"
    tool_result = next(p for p in result.parts if p.kind == "tool_result")
    assert tool_result.payload["error_marker"] == "reported_error"
    media = next(p for p in result.parts if p.kind == "media")
    assert media.payload["declared_mime"] == "image/png"
    assert "YQ==" not in str(media.payload)
    assert any(c.parent_id is not None for c in result.request.containers)


@pytest.mark.parametrize("protocol", PATHS)
def test_protocol_errors_in_successful_http_stream(protocol):
    events = stream_frames(protocol)
    events.insert(2, event({"type": "error", "error": {"type": "overload", "message": "error" * 1000}}, "error" if protocol != "chat" else None))
    result = parse_exchange(exchange(protocol, response=b"".join(events), stream=True))
    assert result.errors
    assert read(result, result.errors[0].message_ref) == "error" * 1000


def test_request_and_response_protocol_conflict_uses_structure():
    ex = exchange("chat")
    result = parse_exchange(replace(ex, path="/v1/messages"))
    assert result.protocol == "chat"
    assert "path_structure_conflict" in result.detection_conflicts
    assert result.coverage.state == "partial"


def test_unknown_protocol_and_unknown_field_preserve_provenance():
    result = parse_exchange(exchange(request={"hello": 1}, response={"world": 2}))
    assert result.coverage.state == "unsupported"
    ex = exchange(response=complete_body("messages") | {"new/field~": "长" * 300})
    result = parse_exchange(ex)
    unknown = next(u for u in result.unknowns if u.protocol_path == "/new~1field~0")
    assert len(unknown.preview) == 256 and unknown.preview_truncated
    raw = ex.response[0].data
    ref = unknown.source_ref
    assert json.loads(raw[slice(*ref.raw_spans[0])]) == "长" * 300
    assert ref.mapping == "exact" and ref.ready_arrival_seq == 2


def test_open_watermark_replay_deterministic_and_immutable():
    ex = exchange("responses", stream=True, response_complete=False, raw_watermark=41, generation_id="g1")
    first, second = parse_exchange(ex), parse_exchange(ex)
    assert first.to_dict() == second.to_dict()
    assert first.content == second.content
    assert "stream_open" in first.coverage.reasons
    assert first.coverage.state == "partial"
    with pytest.raises(TypeError):
        first.parts[0].payload["content"] = "mutate"


def test_source_ref_escaped_json_semantic_size_distinct():
    raw = b'{"id":"m","type":"message","content":[{"type":"text","text":"\\u4e2d\\n\\\""}],"stop_reason":"end_turn"}'
    result = parse_exchange(exchange(response=raw))
    part = response_parts(result, "text")[0]
    ref = next(r for r in part.source_refs if r.json_pointer == "/content/0/text")
    assert raw[slice(*ref.raw_spans[0])] == b'"\\u4e2d\\n\\\""'
    assert read(result, part.payload["content"]) == '中\n"'
    assert part.payload["content"].utf8_bytes == 5


def test_external_history_content_sink_and_chunks():
    from ccwa.protocol.content import MemoryContentSink
    sink = MemoryContentSink(2000000)
    body = {"model": "m", "input": "文😀" * 15000, "instructions": "inst", "previous_response_id": "unrecorded", "conversation": {"id": "c"}}
    result = parse_exchange(exchange("responses", request=body), content_sink=sink)
    assert result.content is None
    assert len(result.request.server_history_refs) == 2
    assert all(len(chunk) <= 32768 and chunk.decode() for chunks in sink.chunks.values() for chunk in chunks)
    assert any(len(chunks) > 1 for chunks in sink.chunks.values())


@pytest.mark.parametrize("reason", ["json_depth_exceeded", "decoded_budget_exceeded", "memory_budget_exceeded", "cancelled"])
def test_resource_limits_are_parser_states_not_capture_mutation(reason):
    body = {"model": "m", "messages": [], "deep": [[[[[[0]]]]]]}
    ex = exchange(request=body)
    limits = {"json_depth_exceeded": ParserLimits(json_depth=3),
              "decoded_budget_exceeded": ParserLimits(decoded_bytes=5),
              "memory_budget_exceeded": ParserLimits(memory_bytes=100),
              "cancelled": ParserLimits()}[reason]
    result = parse_exchange(ex, limits=limits, checkpoint=(lambda: False) if reason == "cancelled" else None)
    assert any(reason in r for r in result.coverage.reasons)
    assert ex.request_complete and ex.response_complete
