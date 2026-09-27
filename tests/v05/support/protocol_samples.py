"""Artificial, credential-free A0 samples; not vendor compatibility evidence.

Shape sources: docs/参考/协议方言与客户端接线调研.md and the Messages
envelopes in tests/proxy_selftest.py. Text, IDs, usage and timing are synthetic.
These fixtures exercise six HTTP shapes; B1 adds independently annotated samples.
"""
from __future__ import annotations

import json

TEXT = "合成回复 😀"
PATHS = {"messages": "/v1/messages", "chat": "/v1/chat/completions", "responses": "/v1/responses"}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def request_body(protocol, *, stream=False):
    result = {"model": "synthetic-model", "stream": stream}
    if protocol == "responses":
        result["input"] = [{"role": "user", "content": "合成输入"}]
    else:
        result["messages"] = [{"role": "user", "content": "合成输入"}]
    if protocol == "messages":
        result["max_tokens"] = 64
    return result


def complete_body(protocol):
    if protocol == "messages":
        return {"id": "msg_fixture", "type": "message", "role": "assistant",
                "model": "synthetic-model", "content": [{"type": "text", "text": TEXT}],
                "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 9, "output_tokens": 4}}
    if protocol == "chat":
        return {"id": "chatcmpl_fixture", "object": "chat.completion", "created": 1,
                "model": "synthetic-model", "choices": [{"index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": TEXT}}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}}
    return {"id": "resp_fixture", "object": "response", "created_at": 1,
            "status": "completed", "model": "synthetic-model",
            "output": [{"id": "item_fixture", "type": "message", "status": "completed",
                        "role": "assistant", "content": [{"type": "output_text", "text": TEXT,
                                                              "annotations": []}]}],
            "usage": {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13}}


def event(value, name=None):
    prefix = f"event: {name}\n".encode() if name else b""
    return prefix + b"data: " + encoded(value) + b"\n\n"


def stream_frames(protocol):
    complete = complete_body(protocol)
    if protocol == "messages":
        initial = complete | {"content": [], "stop_reason": None,
                              "usage": {"input_tokens": 9, "output_tokens": 0}}
        values = [
            {"type": "message_start", "message": initial},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": TEXT}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
             "usage": {"output_tokens": 4}},
            {"type": "message_stop"},
        ]
    elif protocol == "chat":
        base = {"id": "chatcmpl_fixture", "object": "chat.completion.chunk",
                "created": 1, "model": "synthetic-model"}
        return [event(base | {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})
                for delta, finish in [({"role": "assistant", "content": ""}, None),
                                      ({"content": TEXT}, None), ({}, "stop")]] + [
            event(base | {"choices": [], "usage": complete["usage"]}), b"data: [DONE]\n\n"]
    else:
        values = [
            {"type": "response.created", "sequence_number": 0,
             "response": complete | {"status": "in_progress", "output": [], "usage": None}},
            {"type": "response.output_item.added", "sequence_number": 1, "output_index": 0,
             "item": complete["output"][0] | {"status": "in_progress", "content": []}},
            {"type": "response.content_part.added", "sequence_number": 2, "output_index": 0,
             "item_id": "item_fixture", "content_index": 0,
             "part": {"type": "output_text", "text": "", "annotations": []}},
            {"type": "response.output_text.delta", "sequence_number": 3, "output_index": 0,
             "item_id": "item_fixture", "content_index": 0, "delta": TEXT},
            {"type": "response.output_text.done", "sequence_number": 4, "output_index": 0,
             "item_id": "item_fixture", "content_index": 0, "text": TEXT},
            {"type": "response.content_part.done", "sequence_number": 5, "output_index": 0,
             "item_id": "item_fixture", "content_index": 0, "part": complete["output"][0]["content"][0]},
            {"type": "response.output_item.done", "sequence_number": 6, "output_index": 0,
             "item": complete["output"][0]},
            {"type": "response.completed", "sequence_number": 7, "response": complete},
        ]
    return [event(value, value["type"]) for value in values]


def stream_error(protocol):
    value = {"type": "error", "error": {"type": "synthetic_error", "message": "fixture failure"}}
    return event(value, "error" if protocol != "chat" else None)
