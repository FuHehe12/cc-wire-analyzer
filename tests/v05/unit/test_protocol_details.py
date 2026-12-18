"""All parameter token spellings and non-plain content have stable read refs."""
from dataclasses import replace
import json

import pytest

from ccwa.core.errors import AppError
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


@pytest.mark.parametrize("field", ["source_id", "exchange_id"])
def test_restore_shares_only_the_verified_key_of_this_exchange(field):
    data = json.loads(json.dumps(parse_exchange(exchange(stream=True)).to_dict()))
    refs = [r for part in data["parts"] for r in part["source_refs"]]
    assert len(refs) > 2
    refs[-1]["exchange_key"][field] = "00000000-0000-0000-0000-000000000003"
    saved = json.dumps(data)
    first = restore(data)
    assert json.dumps(data) == saved
    assert first.to_dict() == data
    keys = [ref.exchange_key for part in first.parts for ref in part.source_refs]
    assert keys[-1] != first.exchange_key
    assert all(key is first.exchange_key for key in keys[:-1])
    assert restore(data).exchange_key is not first.exchange_key
    refs[-1]["exchange_key"][field] = "broken"
    with pytest.raises(AppError) as caught:
        restore(data)
    assert caught.value.code == "bad_parameter"


def test_nested_restored_payload_is_immutable_and_independent_of_saved_json():
    data = parse_exchange(exchange()).to_dict()
    nested = {"limits": [{"count": 3}], "tags": ["a", "b"]}
    data["parts"][0]["payload"]["details"] = nested
    result = restore(data)
    assert result.to_dict() == data
    details = result.parts[0].payload["details"]
    nested["limits"][0]["count"] = 9
    assert details["limits"][0]["count"] == 3
    assert details["tags"] == ("a", "b")
    with pytest.raises(TypeError):
        details["limits"][0]["count"] = 7
    with pytest.raises(TypeError):
        details["tags"] = ()


def test_media_redacted_reasoning_and_tool_definition_have_full_refs():
    request = {"model": "synthetic", "max_tokens": 20, "tools": [{"name": "x", "input_schema": {"type": "object"}, "strict": True}],
        "messages": [{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "YWJj"}}]}]}
    response = {"id": "r", "type": "message", "role": "assistant", "content": [{"type": "redacted_thinking", "data": "opaque"}], "stop_reason": "end_turn"}
    parsed = parse_exchange(exchange("messages", request=request, response=response))
    for kind, field, needle in (("tool_definition", "content", '"strict":true'), ("media", "location", "YWJj"), ("reasoning", "content", "opaque")):
        part = next(p for p in parsed.parts if p.kind == kind)
        assert needle in b"".join(parsed.content[part.payload[field].read_ref]).decode()
