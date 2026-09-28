"""Clean HTTP EOF does not imply a completed LLM protocol response."""
import httpx
import pytest

from support.protocol_samples import PATHS
from test_capture_http import line, start
from test_query_http import eventually


@pytest.mark.parametrize("protocol", ["messages", "chat", "responses"])
def test_http_eof_without_protocol_terminal_is_interrupted(server, fake_upstream, protocol):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    with httpx.Client(trust_env=False) as client:
        reply = client.post(selected["proxy_url"] + PATHS[protocol], json={"model": "synthetic", "stream": True,
            "messages": [{"role": "user", "content": "read fixture"}]}, headers={"X-Fixture-Mode": "no-terminal"})
        assert reply.status_code == 200
    page = eventually(server, "/api/steps", lambda value: value["data"]["items"] and value["data"]["items"][0]["parse_state"] != "pending")
    row = page["data"]["items"][0]
    assert row["capture_state"] == "complete"
    assert row["status"] == "interrupted"
    filtered = server.request("GET", "/api/steps?status=interrupted")
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["data"]["items"][0]["step_id"] == row["step_id"]
