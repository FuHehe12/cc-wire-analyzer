"""Hand-annotated interleaving, partial-tool and terminal counterexamples."""
import json
import pytest

from ccwa.protocol.service import parse_exchange
from support.protocol_samples import event, complete_body, stream_frames
from test_protocol import exchange, read, response_parts


def messages(events):
    return parse_exchange(exchange(stream=True, response=b"".join(event(e, e["type"]) for e in events)))


def chat(events, upstream="https://api.openai.com"):
    values = [{"object": "chat.completion.chunk", **e} for e in events]
    return parse_exchange(exchange("chat", stream=True, upstream=upstream,
                                  response=b"".join(event(e) for e in values) + b"data: [DONE]\n\n"))


def responses(events):
    return parse_exchange(exchange("responses", stream=True, response=b"".join(event(e, e["type"]) for e in events)))


def test_messages_interleaved_indexes_and_partial_arguments():
    events = [
        {"type": "message_start", "message": {"id": "m", "type": "message", "content": []}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "a", "name": "A", "input": {}}},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "b", "name": "B", "input": {}}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"x":'}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"y":2}'}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '1}'}},
        {"type": "content_block_stop", "index": 1}, {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}, {"type": "message_stop"},
    ]
    out = messages(events)
    calls = {p.payload["call_id"]: p for p in response_parts(out, "tool_call")}
    assert calls["a"].payload["parsed_arguments"] == {"x": 1}
    assert calls["b"].payload["parsed_arguments"] == {"y": 2}
    assert all(p.payload["complete"] for p in calls.values())
    assert out.response.termination.reason == "tool_call"
    assert all(r.event_index is not None for p in calls.values() for r in p.source_refs)
    partial = messages(events[:4])
    a = next(p for p in response_parts(partial, "tool_call") if p.payload["call_id"] == "a")
    assert read(partial, a.payload["arguments"]) == '{"x":'
    assert a.payload["parsed_arguments"] is None and a.payload["argument_error"]
    assert not a.payload["complete"] and partial.coverage.state == "partial"


def test_messages_orphan_delta_conflicting_type_and_signature_visibility():
    out = messages([
        {"type": "content_block_delta", "index": 8, "delta": {"type": "text_delta", "text": "orphan"}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "opaque"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "wrong type"}},
        {"type": "content_block_stop", "index": 0}, {"type": "message_stop"},
    ])
    reasoning = response_parts(out, "reasoning")[0]
    assert reasoning.payload["visibility"] == "signature"
    assert read(out, reasoning.payload["signature_ref"]) == "opaque"
    assert {"orphan_delta", "conflicting_delta_type"} <= {u.reason_code for u in out.unknowns}
    assert not response_parts(out, "text")


def test_chat_interleaved_multiple_candidates_tools_and_usage_locations():
    out = chat([
        {"choices": [{"index": 1, "delta": {"content": "two"}}, {"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": "a", "function": {"name": "A", "arguments": '{"x":'}},
            {"index": 1, "id": "b", "function": {"name": "B", "arguments": '{"y":'}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 1, "id": "b", "function": {"arguments": "2}"}},
            {"id": "a", "function": {"arguments": "1}"}}]},
            "usage": {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 20}}}]},
        {"choices": [{"index": 1, "delta": {"content": "!"}, "finish_reason": "stop"},
                     {"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
         "usage": {"completion_tokens": 10}},
    ])
    assert [c.index for c in out.response.candidates] == [0, 1]
    assert [c.termination.reason for c in out.response.candidates] == ["tool_call", "normal"]
    assert [read(out, p.payload["content"]) for p in response_parts(out, "text")] == ["two!"]
    calls = {p.payload["call_id"]: p for p in response_parts(out, "tool_call")}
    assert calls["a"].payload["parsed_arguments"] == {"x": 1}
    assert calls["b"].payload["parsed_arguments"] == {"y": 2}
    assert out.response.usage.input == 80 and out.response.usage.output == 10


def test_chat_orphan_and_conflicting_id_never_assign_by_array_order():
    out = chat([
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "a", "function": {"name": "A", "arguments": "{"}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"function": {"arguments": "orphan"}}, {"index": 0, "id": "b", "function": {"arguments": "conflict"}}]}}]},
    ])
    assert {"orphan_tool_delta", "conflicting_tool_id"} <= {u.reason_code for u in out.unknowns}
    assert [read(out, p.payload["arguments"]) for p in response_parts(out, "tool_call")] == ["{"]


def test_ollama_full_argument_snapshots_replace():
    out = chat([
        {"system_fingerprint": "fp_ollama", "choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": "a", "function": {"name": "A", "arguments": {"x": 1}}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": {"x": 2}}}]}, "finish_reason": "tool_calls"}]},
    ], upstream="http://synthetic.invalid")
    assert out.provider == "ollama"
    assert response_parts(out, "tool_call")[0].payload["parsed_arguments"] == {"x": 2}


def test_responses_zero_index_done_replaces_and_repetition_preserves_sources():
    item = {"type": "function_call", "id": "i", "call_id": "c", "name": "A", "arguments": ""}
    events = [
        {"type": "response.output_item.added", "output_index": 0, "item": item},
        {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": '{"x":'},
        {"type": "response.function_call_arguments.delta", "item_id": "i", "delta": '1}'},
        {"type": "response.function_call_arguments.done", "output_index": 0, "arguments": '{"x":2}'},
        {"type": "response.output_item.done", "output_index": 0, "item": item | {"arguments": '{"x":2}'}},
        {"type": "response.completed", "response": {"id": "r", "object": "response", "status": "completed", "output": [item | {"arguments": '{"x":2}'}]}},
    ]
    events.insert(4, events[3])
    out = responses(events)
    calls = response_parts(out, "tool_call")
    assert len(calls) == 1
    assert calls[0].payload["parsed_arguments"] == {"x": 2}
    assert read(out, calls[0].payload["arguments"]) == '{"x":2}'
    assert {"append", "finalize"} <= {r.operation for r in calls[0].source_refs}
    assert {1, 2, 3, 4, 5, 6} <= {r.event_index for r in calls[0].source_refs}


def test_responses_orphan_does_not_disappear_behind_final_snapshot():
    out = responses([
        {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": "orphan"},
        {"type": "response.completed", "response": complete_body("responses")},
    ])
    assert any(u.reason_code == "orphan_delta" for u in out.unknowns)
    assert read(out, response_parts(out, "text")[0].payload["content"]) == "合成回复 😀"


def test_responses_reasoning_summary_encryption_media_server_and_results():
    body = complete_body("responses") | {"output": [
        {"type": "reasoning", "id": "r", "summary": [{"type": "summary_text", "text": "summary"}],
         "content": [{"type": "reasoning_text", "text": "plain"}], "encrypted_content": "cipher"},
        {"type": "web_search_call", "id": "w", "status": "completed", "action": {"type": "search", "query": "q"}},
        {"type": "message", "role": "assistant", "content": [{"type": "output_audio", "data": "YQ=="}]},
    ]}
    out = parse_exchange(exchange("responses", response=body))
    assert {p.payload["visibility"] for p in response_parts(out, "reasoning")} == {"summary", "plain", "encrypted"}
    assert response_parts(out, "tool_call")[0].payload["execution"] == "server"
    assert response_parts(out, "media")[0].payload["media_type"] == "output_audio"


@pytest.mark.parametrize("protocol", ["messages", "chat", "responses"])
def test_unknown_future_event_retained_with_original_event_source(protocol):
    events = stream_frames(protocol)
    extra = {"type": "future.event", "secret_extension": "kept"}
    events.insert(1, event(extra, "future.event"))
    out = parse_exchange(exchange(protocol, stream=True, response=b"".join(events)))
    assert any(u.source_ref.event_index == 1 and "future.event" in u.preview for u in out.unknowns)


@pytest.mark.parametrize("body", [
    {"choices": [{"index": None}]}, {"choices": [None]}, {"choices": {}},
    {"choices": [{"index": 0, "delta": None}]}, {"choices": [{"index": 0, "delta": {"tool_calls": [None]}}]},
])
def test_malformed_chat_shapes_report_unknown_not_crash(body):
    out = chat([body])
    assert out.unknowns


@pytest.mark.parametrize("protocol", ["messages", "responses"])
@pytest.mark.parametrize("value", [None, True, 0, [], {}, {"bad": 1}])
def test_non_string_event_type_never_crashes(protocol, value):
    out = parse_exchange(exchange(protocol, stream=True, response=event({"type": value})))
    assert out.unknowns and out.coverage.state != "complete"
