"""Trial D: actual capture -> public HTTP/CLI, with independent synthetic truth."""
from concurrent.futures import ThreadPoolExecutor
import json
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

import httpx
import pytest

from support.processes import run_cli
from support.protocol_samples import PATHS, encoded
from support.trial_samples import CALL_ID, cases
from test_capture_http import command, line, start
from test_query_http import eventually


def page(server, path):
    response = server.request("GET", path, timeout=15)
    assert response.status_code == 200, response.text[:2000]
    return response.json()


def items(server, path):
    first = current = page(server, path)
    result = list(current["data"]["items"])
    while current["next"]["page"]:
        current = page(server, current["next"]["page"])
        assert current["snapshot_id"] == first["snapshot_id"]
        result.extend(current["data"]["items"])
    return first, result


def cli_part(isolated, link):
    target = urlsplit(link)
    fields = target.path.split("/")
    args = ["query", "steps.part", "--id", unquote(fields[3]), "--part", unquote(fields[5])]
    for key, value in parse_qsl(target.query):
        args.extend(("--param", key + "=" + value))
    response = run_cli(isolated, *args, timeout=20)
    assert response.returncode == 0, response.stderr
    return json.loads(response.stdout)


def finish_content(server, isolated, initial, snapshot, *, cli=False):
    joined, link = initial["text"], initial["read_link"]
    if initial["is_last"]:
        return joined
    count = 0
    while link:
        current = cli_part(isolated, link) if cli else page(server, link)
        assert current["snapshot_id"] == snapshot
        value = current["data"]
        assert value["offset_chars"] == len(joined)
        assert value["content_hash"] == initial["content_hash"]
        joined += value["text"]
        assert value["total_chars"] == initial["total_chars"]
        assert current["next"]["page"] is None
        following = current["next"]["parts"]
        assert len(following) <= 1
        link = following[0] if following else None
        assert bool(link) == (not value["is_last"])
        count += 1
        assert count < 100, "Content continuation failed to advance"
    assert len(joined) == initial["total_chars"]
    return joined


def prepare(server, fake_upstream):
    token = server.exchange()["ui_token"]
    config = page_with_token(server, "/api/ui/config", token)
    assert config["retention"]["retention_days"] == 30
    saved = command(server, "/api/ui/config", {"expected_revision": config["revision"],
        "changes": {"retention": {"retention_days": 0, "cache_days": 7}}}, token)
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["retention"]["retention_days"] == 0
    selected = line(server, fake_upstream.url, token)
    # This is the public Agent recording owner. A synthetic UI owner without
    # native heartbeats would correctly expire during long CLI reads.
    assert start(server, [selected["line_id"]]).status_code == 200
    return selected


def page_with_token(server, path, token):
    response = server.request("GET", path, headers={"X-CCWA-UI-Token": token})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def transmit(selected, case, *, follow=False):
    request = case["follow"] if follow else case["request"]
    headers = case["headers"] | {"Content-Type": "application/json"}
    headers["X-Fixture-Reply"] = case["key"] + ("-follow" if follow else "")
    with httpx.Client(trust_env=False, timeout=30) as client:
        reply = client.post(selected["proxy_url"] + PATHS[case["protocol"]],
                            content=encoded(request), headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.content


def ready_steps(server, count):
    return eventually(server, "/api/steps?limit=100&max_bytes=131072", lambda value:
        len(value["data"].get("items", [])) == count and
        all(row["membership"] == "computed" for row in value["data"]["items"]), timeout=90)


def test_four_sessions_three_protocols_full_public_reading(server, fake_upstream, isolated_env):
    selected, samples = prepare(server, fake_upstream), cases()
    assert not (isolated_env.home / "updates/install-state.json").exists()
    fake_upstream.replies.update({case["key"]: case["answer"] for case in samples})
    fake_upstream.replies.update({case["key"] + "-follow": case["follow_answer"] for case in samples})
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(lambda case: transmit(selected, case), samples))
    assert replies == [encoded(case["answer"]) for case in samples]
    first = ready_steps(server, 4)
    before, sessions = items(server, "/api/sessions?limit=2&max_bytes=16384")
    assert {(row["client"], row["client_session_id"]) for row in sessions} == {
        (case["client"], case["session"]) for case in samples}
    assert len({row["session_id"] for row in sessions}) == 4
    ids = {(row["client"], row["client_session_id"]): row["session_id"] for row in sessions}
    # The same reported session key finds both clients; explicit client narrows it.
    assert len(items(server, "/api/sessions?client_session_id=same-a")[1]) == 2
    for case in samples:
        found = items(server, "/api/sessions?" + urlencode({"client": case["client"],
            "client_session_id": case["session"]}))[1]
        assert [row["session_id"] for row in found] == [ids[case["client"], case["session"]]]
        step = next(row for row in first["data"]["items"] if row["model"] == case["key"])
        detail = page(server, f"/api/steps/{step['step_id']}?snapshot_id={first['snapshot_id']}")
        for direction, expected in (("request", encoded(case["request"])), ("response", encoded(case["answer"]))):
            raw = server.request("GET", detail["data"]["raw_links"][direction])
            assert raw.status_code == 206 and raw.content == expected
            assert raw.headers["Content-Range"] == f"bytes 0-{len(expected)-1}/{len(expected)}"
        reasoning = [part for part in detail["data"]["parts"]
                     if part["direction"] == "response" and part["kind"] == "reasoning"]
        for visibility, text in case["visible"].items():
            matching = [part for part in reasoning if part["visibility"] == visibility and part["field"] == "content"]
            assert len(matching) == 1, reasoning
            assert page(server, matching[0]["read_link"])["data"]["text"] == text
        for visibility in case["hidden"]:
            hidden = [part for part in reasoning if part["visibility"] == visibility]
            assert hidden and all(part["preview"] is None for part in hidden)
    pending = items(server, "/api/tool-calls?max_bytes=32768")[1]
    assert len(pending) == 4 and {row["call_id"] for row in pending} == {CALL_ID}
    assert all(row["visible_result_count"] == 0 for row in pending)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda case: transmit(selected, case, follow=True), samples))
    ready_steps(server, 8)
    # Old snapshots do not acquire the four newly arrived result requests.
    frozen = items(server, "/api/sessions?" + urlencode({"snapshot_id": before["snapshot_id"], "limit": 2}))[1]
    assert frozen == sessions
    assert sum(row["step_count"] for row in frozen) == 4
    fresh, sessions = items(server, "/api/sessions?limit=2&max_bytes=16384")
    assert len(sessions) == 4 and all(row["step_count"] == 2 for row in sessions)
    _, calls = items(server, "/api/tool-calls?max_bytes=32768")
    assert len(calls) == 4 and len({row["tool_call_id"] for row in calls}) == 4
    for case in samples:
        sid = ids[case["client"], case["session"]]
        scope = urlencode({"session": sid})
        scoped_page, scoped = items(server, "/api/steps?" + scope)
        scope += "&snapshot_id=" + scoped_page["snapshot_id"]
        assert len(scoped) == 2 and {row["model"] for row in scoped} == {case["key"]}
        scoped_calls = items(server, "/api/tool-calls?" + scope)[1]
        assert len(scoped_calls) == 1
        target = scoped_calls[0]["tool_call_id"]
        value = page(server, "/api/tool-calls/" + quote(target, safe="") + "?" + scope + "&max_bytes=16384")
        assert value["data"]["observed_only"] is True
        assert json.loads(value["data"]["input"]["text"]) == case["args"]
        assert len(value["data"]["results"]) == 1, value["data"]
        content = value["data"]["results"][0]["content"]
        assert finish_content(server, isolated_env, content, value["snapshot_id"]) == case["result"]
        if case["key"] == "claude-same-a":
            assert not content["is_last"] and value["next"]["parts"]
            assert finish_content(server, isolated_env, content, value["snapshot_id"], cli=True) == case["result"]
    excluded = ids["claude_code", "same-a"]
    remaining = items(server, "/api/steps?" + urlencode({"exclude_session": excluded}))[1]
    assert len(remaining) == 6 and all(row["session_id"] != excluded for row in remaining)
    cli = run_cli(isolated_env, "query", "steps.list", "--exclude-session", excluded, "--limit", "100")
    assert cli.returncode == 0, cli.stderr
    assert {row["step_id"] for row in json.loads(cli.stdout)["data"]["items"]} == {row["step_id"] for row in remaining}
    # A delayed replay of the same result is another occurrence, not another call.
    transmit(selected, samples[0], follow=True)
    ready_steps(server, 9)
    repeated = items(server, "/api/tool-calls?" + urlencode({"session": excluded}))[1]
    assert len(repeated) == 1
    assert repeated[0]["visible_result_count"] == 2
    assert not (isolated_env.home / "updates/install-state.json").exists()


@pytest.mark.parametrize("protocol", ["messages", "chat", "responses"])
def test_trial_interrupted_stream_retains_readable_evidence(server, fake_upstream, protocol):
    selected = prepare(server, fake_upstream)
    request = {"model": "trial-interrupted", "stream": True,
               "input" if protocol == "responses" else "messages": [{"role": "user", "content": "question"}]}
    with httpx.Client(trust_env=False, timeout=10) as client:
        response = client.post(selected["proxy_url"] + PATHS[protocol], json=request,
                               headers={"X-Fixture-Mode": "no-terminal"})
    assert response.status_code == 200
    result = ready_steps(server, 1)
    step = result["data"]["items"][0]
    assert step["parse_state"] == "partial" and step["status"] == "interrupted", step
    detail = page(server, f"/api/steps/{step['step_id']}")
    raw = server.request("GET", detail["data"]["raw_links"]["response"])
    assert raw.status_code == 206 and raw.content == response.content
    assert raw.headers["Content-Range"] == f"bytes 0-{len(response.content)-1}/{len(response.content)}"
    assert any(part["direction"] == "response" and part["kind"] == "text" for part in detail["data"]["parts"])
