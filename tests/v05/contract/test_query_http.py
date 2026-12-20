"""Real service replay, frozen API content, safe HTML and binary ranges."""
import time
from urllib.parse import urlsplit

import httpx
import pytest

from test_capture_http import line, start


@pytest.mark.parametrize("operation", ["search", "sessions"])
def test_non_utf8_query_is_rejected_instead_of_becoming_a_false_miss(server, operation):
    # Windows Git Bash/curl can percent-encode GBK command-line arguments.
    response = server.request("GET", f"/api/{operation}?q=%d5%fb%c0%ed%b7%a2%b2%bc%ce%c4%b5%b5")
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "bad_parameter"
    assert response.json()["error"]["details"] == {"field": "query", "reason": "utf8_required"}
    for query in ("%E6%95%B4%E7%90%86", "%25d5%25fb"):
        valid = server.request("GET", f"/api/{operation}?q={query}")
        assert valid.status_code == 200, valid.text


def eventually(server, path, predicate, timeout=15):
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        response = server.request("GET", path)
        assert response.status_code in (200, 202), response.text
        if predicate(response.json()):
            return response.json()
        time.sleep(.1)
    raise AssertionError({"reason": "Replay did not publish before deadline", "page": response.json(),
                          "runtime": server.request("GET", "/api/runtime").json()})


def all_steps(server, timeout=15):
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        page = server.request("GET", "/api/steps?limit=5").json()
        rows = list(page["data"]["items"])
        while page["next"]["page"]:
            page = server.request("GET", page["next"]["page"]).json()
            rows.extend(page["data"]["items"])
        if len(rows) == 2 and all(row["membership"] == "computed" for row in rows):
            return rows
        time.sleep(.1)
    raise AssertionError("Two frozen steps were not ready")


def test_head_probe_preserves_upstream_status_without_guessing_client_from_bun(server, fake_upstream):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    with httpx.Client(trust_env=False) as client:
        for count, (path, status) in enumerate((("/api/hello", 200), ("/missing", 404)), 1):
            response = client.head(selected["proxy_url"] + path, headers={"User-Agent": "Bun/1.4.4"})
            assert response.status_code == status and response.content == b""
            assert response.headers["Content-Type"] == "application/json"
            seen = fake_upstream.received.get(timeout=3)
            assert (seen["method"], seen["target"], seen["body"]) == ("HEAD", path, b"")
            assert httpx.Headers(seen["headers"])["User-Agent"] == "Bun/1.4.4"
            page = eventually(server, "/api/steps?limit=5", lambda p: len(p["data"]["items"]) == count
                              and all(row["parse_state"] != "pending" for row in p["data"]["items"]))
            row = page["data"]["items"][0]
            assert row["client"] == "unknown"
            assert (row["status"] == "upstream_error") == (status == 404)


def test_record_replay_detail_raw_and_read_formats(server, fake_upstream):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    body = b'{"model":"synthetic","stream":true,"messages":[{"role":"user","content":"<script>alert(1)</script>"}]}'
    with httpx.Client(trust_env=False) as client:
        response = client.post(selected["proxy_url"]+"/v1/messages?api_key=fixture-secret", content=body)
        assert response.status_code == 200
    page = eventually(server, "/api/steps?limit=5", lambda value: value["data"]["items"] and value["data"]["items"][0]["parse_state"] == "complete")
    step = page["data"]["items"][0]
    assert step["model"] == "synthetic"
    assert step["membership"] == "computed"
    assert step["session_id"] is None  # No client identity was reported in this request.
    detail = server.request("GET", f"/api/steps/{step['step_id']}?snapshot_id={page['snapshot_id']}")
    assert detail.status_code == 200, detail.text
    outlines = detail.json()["data"]["parts"]
    assert outlines
    user_input = next(part for part in outlines if part["direction"] == "request" and part["role"] == "user")
    assert user_input["message_index"] == 0 and user_input["is_new_input"]
    assert user_input["preview"] == "<script>alert(1)</script>"
    directory = server.request("GET", f"/api/steps/{step['step_id']}?snapshot_id={page['snapshot_id']}&limit=1&max_bytes=6000").json()
    paged = list(directory["data"]["parts"])
    while directory["next"]["page"]:
        following = server.request("GET", directory["next"]["page"])
        assert following.status_code == 200, following.text
        assert len(following.content) <= 6000
        directory = following.json()
        assert directory["snapshot_id"] == page["snapshot_id"]
        paged.extend(directory["data"]["parts"])
    assert paged == outlines
    for part in outlines:
        response = server.request("GET", part["read_link"])
        assert response.status_code == 200, response.text
        assert response.json()["snapshot_id"] == page["snapshot_id"]
    raw = detail.json()["data"]["raw_links"]["request"]
    response = server.request("GET", raw, headers={"Range": "bytes=3-10"})
    assert response.status_code == 206, response.text
    assert response.content == body[3:11]
    assert response.headers["Content-Range"] == f"bytes 3-10/{len(body)}"
    assert server.request("GET", raw, headers={"Range": "bytes=0-1,4-5"}).status_code == 416
    html = server.request("GET", user_input["read_link"]+"&format=html")
    assert html.status_code == 200
    assert "<script>alert" not in html.text
    assert "default-src 'none'" in html.headers["Content-Security-Policy"]
    markdown = server.request("GET", f"/api/steps/{step['step_id']}?snapshot_id={page['snapshot_id']}&format=markdown")
    assert markdown.status_code == 200 and "text/markdown" in markdown.headers["Content-Type"]


def test_reported_session_timeline_and_step_projections_over_real_http(server, fake_upstream):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    headers = {"user-agent": "claude-cli/2.1.280 (external, cli)", "x-claude-code-session-id": "synthetic-session"}
    with httpx.Client(trust_env=False) as client:
        for text in ("synthetic first task", "synthetic next task"):
            response = client.post(selected["proxy_url"]+"/v1/messages", json={"model": "synthetic", "max_tokens": 30,
                "messages": [{"role": "user", "content": text}]}, headers=headers)
            assert response.status_code == 200
    rows = all_steps(server)
    assert rows[0]["session_id"] == rows[1]["session_id"] and rows[0]["session_id"]
    sessions = server.request("GET", "/api/sessions?client_session_id=synthetic-session")
    assert sessions.status_code == 200, sessions.text
    item = sessions.json()["data"]["items"][0]
    assert item["step_count"] == 2 and item["input_preview"] == "synthetic first task"
    session_id = item["session_id"]
    for suffix in ("", "/turns", "/timeline"):
        result = server.request("GET", f"/api/sessions/{session_id}{suffix}")
        assert result.status_code == 200, result.text
    target = next(row for row in rows if row["preview"] == "synthetic next task")
    graph = server.request("GET", f"/api/sessions/{session_id}/timeline?turn_id={target['turn_id']}&snapshot_id={sessions.json()['snapshot_id']}")
    assert graph.status_code == 200, graph.text
    assert graph.json()["data"]["coverage"]["total_steps"] == 1
    assert [node["step_id"] for node in graph.json()["data"]["nodes"]] == [target["step_id"]]
    assert graph.json()["data"]["external_refs"]
    assert server.request("GET", f"/api/sessions/{session_id}/timeline?turn_id=").status_code == 400
    for fields in ("timing", "changes"):
        result = server.request("GET", "/api/steps?client_session_id=synthetic-session&fields="+fields)
        assert result.status_code == 200, result.text
        assert result.json()["data"]["fields"] == fields
        assert result.json()["data"]["rows"]
