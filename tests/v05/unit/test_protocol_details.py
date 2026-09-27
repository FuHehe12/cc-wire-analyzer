"""All parameter token spellings and non-plain content have stable read refs."""
from dataclasses import replace
import json

from ccwa.protocol.restore import restore
from ccwa.protocol.service import parse_exchange
from ccwa.protocol.types import WireChunk
from test_protocol import exchange


def test_parameter_metadata_keeps_original_json_tokens_and_dto_roundtrip():
    body = b'{"model":"synthetic","max_tokens":2,"temperature":1e-2,"stream":false,"stop_sequences":[],"metadata":null,"future":"\\u4e2d" ,"messages":[{"role":"user","content":"hi"}]}'
    parsed = parse_exchange(replace(exchange("messages"), request=(WireChunk(body, 0, 1),)))
    fields = {part.payload["parameter_path"]: part for part in parsed.parts if part.kind == "parameter"}
    def text(path):
        return b"".join(parsed.content[fields[path].payload["content"].read_ref]).decode()
    assert text("/temperature") == "1e-2"
    assert text("/future") == '"\\u4e2d"'
    assert text("/metadata") == "null" and text("/stop_sequences") == "[]" and text("/stream") == "false"
    assert all(part.source_refs[0].json_pointer in fields for part in fields.values())
    restored = restore(json.loads(json.dumps(parsed.to_dict())))
    assert restored.to_dict() == parsed.to_dict()
    assert restored.request.parameters[0].path == "/model"


def test_media_redacted_reasoning_and_tool_definition_have_full_refs():
    request = {"model": "synthetic", "max_tokens": 20, "tools": [{"name": "x", "input_schema": {"type": "object"}, "strict": True}],
        "messages": [{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "YWJj"}}]}]}
    response = {"id": "r", "type": "message", "role": "assistant", "content": [{"type": "redacted_thinking", "data": "opaque"}], "stop_reason": "end_turn"}
    parsed = parse_exchange(exchange("messages", request=request, response=response))
    for kind, field, needle in (("tool_definition", "content", '"strict":true'), ("media", "location", "YWJj"), ("reasoning", "content", "opaque")):
        part = next(p for p in parsed.parts if p.kind == kind)
        assert needle in b"".join(parsed.content[part.payload[field].read_ref]).decode()
