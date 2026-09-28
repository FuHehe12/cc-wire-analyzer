"""M-01: inline tool evidence uses the response budget without rereading prefixes."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from ccwa.query.cursors import canonical
from test_timeline_store import system, record, publish, read


def setup_call(system, result):
    call = {"type":"tool_use", "id":"call", "name":"Read", "input":{"file_path":"fixture.txt"}}
    record(system, response={"type":"message", "role":"assistant", "model":"synthetic",
        "content":[call], "stop_reason":"tool_use"})
    record(system, stamp=1780185600000000, request={"model":"synthetic", "messages":[
        {"role":"user", "content":"hello"}, {"role":"assistant", "content":[call]},
        {"role":"user", "content":[{"type":"tool_result", "tool_use_id":"call", "content":result}]}]})
    publish(system)
    return read(system, "tools.list")["data"]["items"][0]["tool_call_id"]


def test_q06_48000_ascii_result_and_parameters_fit_one_response(system):
    result = "a" * 48000
    identity = setup_call(system, result)
    page = read(system, "tools.get", {"client_session_id":"s", "max_bytes":65536}, {"id":identity})
    assert json.loads(page["data"]["input"]["text"]) == {"file_path":"fixture.txt"}
    assert page["data"]["results"][0]["content"]["text"] == result
    assert page["next"] == {"page":None, "parts":[]}
    assert len(canonical(page)) < 56000


@pytest.mark.parametrize("result", ["x" * 48000, '😀\\\n"' * 12000], ids=["ascii", "escaped-unicode"])
def test_budgeted_unicode_preview_links_start_after_delivered_characters(system, result):
    identity = setup_call(system, result)
    page = read(system, "tools.get", {"client_session_id":"s", "max_bytes":12000}, {"id":identity})
    value = page["data"]["results"][0]["content"]
    assert value["text"] and not value["is_last"]
    assert result.startswith(value["text"])
    offset = parse_qs(urlsplit(value["read_link"]).query).get("offset_chars")
    assert offset == [str(len(value["text"]))]
    assert 10000 <= len(canonical(page)) <= 12000
