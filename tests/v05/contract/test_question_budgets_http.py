"""Q-06/Q-12 budgets through actual proxy capture and public HTTP reads."""
import json
import time
from urllib.parse import quote
import httpx
from test_capture_http import line, start
from test_query_http import eventually
from support import upstream


def capture_pair(server, fake_upstream, requests, *, first_answer=None, monkeypatch=None, chat=False):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    original = upstream.complete_body
    with httpx.Client(trust_env=False, timeout=90) as client:
        for index, request in enumerate(requests):
            if first_answer is not None:
                monkeypatch.setattr(upstream, "complete_body", lambda protocol, index=index: first_answer if index == 0 else original(protocol))
            path = "/v1/chat/completions" if chat else "/v1/messages"
            headers = {"User-Agent": "dsh"} if chat else {
                "User-Agent": "claude-cli/2.1.280", "X-Claude-Code-Session-Id": "budget-session"}
            response = client.post(selected["proxy_url"] + path, json=request, headers=headers)
            assert response.status_code == 200
    page = eventually(server, "/api/steps?limit=5", lambda value: len(value["data"]["items"]) == 2 and
        all(row.get("membership") == "computed" for row in value["data"]["items"]), timeout=180)
    return list(reversed(page["data"]["items"]))


def test_q06_48000_char_tool_result_one_http_call(server, fake_upstream, monkeypatch):
    answer = {"id": "r", "type": "message", "role": "assistant", "model": "synthetic", "content": [
        {"type": "tool_use", "id": "call", "name": "Read", "input": {"file_path": "synthetic.txt"}}], "stop_reason": "tool_use"}
    text = "完整😀"*16000
    initial = {"model": "synthetic", "max_tokens": 20, "messages": [{"role": "user", "content": "question"}]}
    follow = initial | {"messages": [*initial["messages"], {"role": "assistant", "content": answer["content"]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call", "content": text}]}]}
    capture_pair(server, fake_upstream, [initial, follow], first_answer=answer, monkeypatch=monkeypatch)
    calls = server.request("GET", "/api/tool-calls").json()["data"]["items"]
    call = next(item for item in calls if item["name"] == "Read")
    stamp = time.monotonic()
    response = server.request("GET", "/api/tool-calls/" + quote(call["tool_call_id"], safe="") + "?max_bytes=200000", timeout=10)
    assert response.status_code == 200, response.text[:2000]
    value = response.json()
    assert value["next"]["page"] is None and value["coverage"]["complete"]
    assert json.loads(value["data"]["input"]["text"]) == {"file_path": "synthetic.txt"}
    content = value["data"]["results"][0]["content"]
    assert content["is_last"] and content["text"] == text
    assert len(response.content) < len(text.encode())+16000
    print({"question": "Q-06", "calls": 1, "chars": len(text), "bytes": len(response.content), "seconds": round(time.monotonic()-stamp, 3)})


def test_q09_q12_system_and_definitions_with_23_tools_fits_both_budgets(server, fake_upstream):
    def task(system, tools):
        return {"model": "synthetic", "max_tokens": 20, "tools": tools, "messages": [
            {"role": "system", "content": system}, {"role": "user", "content": "hello"}]}

    tools = [{"type": "function", "function": {"name": f"Read_{i}", "description": "sample " * 106,
              "parameters": {"type": "object", "properties": {"unit": {"type": "string"}}}}} for i in range(23)]
    a, b = capture_pair(server, fake_upstream, [task("title", []), task("main", tools)], chat=True)
    assert a["protocol"] == b["protocol"] == "chat" and a["parse_state"] == b["parse_state"] == "complete"
    changes = server.request("GET", "/api/steps?fields=changes&max_bytes=32768")
    assert changes.status_code == 200 and not changes.json()["next"]["page"]
    remaining = 32768 - len(changes.content)
    response = server.request("GET", "/api/compare", params={"a": a["step_id"], "b": b["step_id"],
        "part": "system_and_definitions", "max_bytes": remaining})
    assert response.status_code == 200 and len(response.content) <= remaining
    result = response.json()
    assert not result["next"]["page"] and result["coverage"]["complete"]
    rows = result["data"]["changes"]
    assert [json.loads(r["b_text"]) for r in rows if r["operation"] == "insert"] == tools
    assert [(r["a_text"], r["b_text"]) for r in rows if r["operation"] == "replace"] == [("title", "main")]


def test_q12_five_mib_prompt_insertion_and_tools_one_http_call(server, fake_upstream):
    line_text = "Preserve exact source evidence and identify missing observations.\n"
    text = (line_text * (5*1024*1024//len(line_text)+1))[:5*1024*1024]
    tool = {"name": "Read", "description": "Read synthetic fixture", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}}
    initial = {"model": "synthetic", "max_tokens": 20, "system": text, "tools": [tool], "messages": [{"role": "user", "content": [
        {"type": "text", "text": "question"}, {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "c3ludGhldGlj"}}]}]}
    follow = initial | {"system": "added"+text, "tools": [tool | {"name": "Extra", "description": "New tool"}, tool]}
    a, b = capture_pair(server, fake_upstream, [initial, follow])
    stamp = time.monotonic()
    response = server.request("GET", f"/api/compare?a={a['step_id']}&b={b['step_id']}&part=system_and_tools&max_bytes=32768", timeout=15)
    assert response.status_code == 200, response.text[:2000]
    value = response.json()
    assert value["next"]["page"] is None and len(response.content) <= 32768
    changes = [item for item in value["data"]["changes"] if item["kind"] == "change"]
    assert changes and all(item["operation"] == "insert" for item in changes)
    assert any(item["b_text"] == "added" for item in changes)
    print({"question": "Q-12", "calls": 1, "input_bytes_per_system": len(text.encode()), "bytes": len(response.content), "seconds": round(time.monotonic()-stamp, 3)})
