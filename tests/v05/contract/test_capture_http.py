"""A1 real isolated HTTP: durable commands, transparent gzip and ownership."""
import gzip
import json
from uuid import uuid4

import httpx

from ccwa.store import CaptureStore


def command(server, path, body, token=None, key=None):
    headers = {"Idempotency-Key": key or str(uuid4())}
    if token:
        headers["X-CCWA-UI-Token"] = token
    return server.request("POST", path, json=body, headers=headers)


def runtime(server):
    return server.request("GET", "/api/runtime").json()["data"]


def line(server, upstream, token):
    response = command(server, "/api/ui/lines", {"upstream_url": upstream}, token)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def start(server, ids, token=None, key=None):
    return command(server, "/api/recording/start", {"mode": "manual", "line_ids": ids,
        "expected_runtime_revision": runtime(server)["runtime_revision"]}, token, key)


def test_other_loopback_gateway_warning_reaches_runtime_over_http(server, fake_upstream):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    warnings = runtime(server)['health'].get('upstreams', [])
    assert any(item['line_id'] == selected['line_id'] and 'loopback_upstream' in item['warnings'] for item in warnings)


def test_commands_require_capability_and_durable_idempotency(server, fake_upstream):
    assert command(server, "/api/ui/lines", {"upstream_url": fake_upstream.url}).status_code == 403
    token = server.exchange()["ui_token"]
    headers = {"X-CCWA-UI-Token": token}
    assert server.request("POST", "/api/ui/lines", json={"upstream_url": fake_upstream.url}, headers=headers).status_code == 400
    key = str(uuid4())
    first = command(server, "/api/ui/lines", {"upstream_url": fake_upstream.url}, token, key)
    repeated = command(server, "/api/ui/lines", {"upstream_url": fake_upstream.url}, token, key)
    assert first.status_code == repeated.status_code == 200, first.text
    assert first.json()["data"] == repeated.json()["data"]
    assert runtime(server)["active_lines"] == 1
    changed = command(server, "/api/ui/lines", {"upstream_url": fake_upstream.url + "/v1"}, token, key)
    assert changed.json()["error"]["code"] == "idempotency_conflict"
    selected = first.json()["data"]
    body = {"mode": "manual", "line_ids": [selected["line_id"]],
            "expected_runtime_revision": runtime(server)["runtime_revision"]}
    key = str(uuid4())
    began = command(server, "/api/recording/start", body, token, key)
    assert began.status_code == 200, began.text
    replay = command(server, "/api/recording/start", body, token, key)
    assert replay.json()["data"] == began.json()["data"]
    assert len(runtime(server)["recording_sessions"]) == 1


def test_gzip_duplicate_headers_queries_and_wire_recording(server, fake_upstream, isolated_env):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url + "?base=1&base=2", token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    request = gzip.compress(json.dumps({"stream": True, "messages": [], "model": "synthetic"}).encode(), mtime=0)
    headers = [("Content-Encoding", "gzip"), ("Accept-Encoding", "gzip"),
               ("X-Fixture-Encoding", "gzip"), ("X-Repeat", "one"), ("X-Repeat", "two"),
               ("Authorization", "synthetic-secret")]
    with httpx.Client(trust_env=False, timeout=5) as client:
        with client.stream("POST", selected["proxy_url"] + "/v1/messages?a=&a=+%20", headers=headers, content=request) as response:
            assert response.status_code == 200
            assert response.headers.get_list("X-Fixture-Repeat") == ["one", "two"]
            raw_response = b"".join(response.iter_raw())
    observed = fake_upstream.received.get(timeout=2)
    assert observed["target"] == "/v1/messages?base=1&base=2&a=&a=+%20"
    assert observed["body"] == request
    assert [(k, v) for k, v in observed["headers"] if k.lower() == "x-repeat"] == [("X-Repeat", "one"), ("X-Repeat", "two")]
    assert gzip.decompress(raw_response)
    server.finish(graceful=True)
    store = CaptureStore(isolated_env.home)
    try:
        store.start()
        exchanges = store.list_exchanges()
        assert len(exchanges) == 1
        step = exchanges[0]["step_id"]
        assert store.read_raw(step, "request").bytes == request
        assert store.read_raw(step, "response").bytes == raw_response
        assert store.read_raw(step, "response").capture_state == "complete"
    finally:
        store.close()


def test_detach_only_owner_and_relay_remains(server, fake_upstream):
    session = server.exchange()
    token = session["ui_token"]
    ui_line = line(server, fake_upstream.url, token)
    agent_line = line(server, fake_upstream.url, token)
    assert start(server, [ui_line["line_id"]], token).status_code == 200
    assert start(server, [agent_line["line_id"]]).status_code == 200
    assert start(server, [ui_line["line_id"]]).json()["error"]["code"] == "recording_owned"
    response = server.request("POST", "/internal/ui-session/detach", json={}, headers={"X-CCWA-UI-Token": token})
    assert response.status_code == 200
    state = runtime(server)
    assert len(state["recording_sessions"]) == 1
    assert state["recording_sessions"][0]["line_ids"] == [agent_line["line_id"]]
    assert state["active_lines"] == 2
    with httpx.Client(trust_env=False) as client:
        reply = client.post(ui_line["proxy_url"] + "/v1/messages", json={"stream": False})
        assert reply.status_code == 200
    stopped = command(server, "/api/recording/stop", {"expected_runtime_revision": runtime(server)["runtime_revision"]})
    assert stopped.status_code == 200
    assert stopped.json()["data"]["active_lines"] == 2


def test_takeover_detach_restores_only_owned_field(server, fake_upstream, isolated_env):
    from pathlib import Path
    path = Path(isolated_env.env["CCWA_V05_CLAUDE_SETTINGS"])
    original = path.read_bytes()
    session = server.exchange()
    token = session["ui_token"]
    selected = command(server, "/api/ui/lines", {"upstream_url": fake_upstream.url,
        "origin_kind": "takeover", "client": "claude"}, token).json()["data"]
    response = command(server, "/api/recording/start", {"mode": "takeover", "line_ids": [selected["line_id"]],
        "expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
    assert response.status_code == 200, response.text
    assert json.loads(path.read_bytes())["env"]["ANTHROPIC_BASE_URL"] == selected["proxy_url"]
    response = server.request("POST", "/internal/ui-session/detach", json={}, headers={"X-CCWA-UI-Token": token})
    assert response.status_code == 200, response.text
    assert path.read_bytes() == original
    assert runtime(server)["active_lines"] == 1
    assert not (isolated_env.home / "takeover" / "lease.json").exists()


def test_upload_first_chunk_reaches_upstream_before_client_finishes(server, fake_upstream):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    def chunks():
        yield b'{"stream":false,"messages":['
        assert fake_upstream.upload_first.wait(2), "proxy buffered the entire upload"
        yield b']}'
    with httpx.Client(trust_env=False, timeout=5) as client:
        assert client.post(selected["proxy_url"] + "/v1/messages", content=chunks()).status_code == 200


def test_storage_failure_keeps_forwarding_and_reports_health(server, fake_upstream, isolated_env):
    from datetime import datetime, timezone
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    # Only this test's new data home: a directory blocks creating raw.sqlite.
    # The application partitions captures by the host's local calendar date.
    blocked = isolated_env.home / "local" / datetime.now().astimezone().date().isoformat() / "raw.sqlite"
    blocked.mkdir(parents=True)
    with httpx.Client(trust_env=False, timeout=5) as client:
        result = client.post(selected["proxy_url"] + "/v1/messages", json={"stream": False})
        assert result.status_code == 200
    import time
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        health = runtime(server)["health"]
        if health["capture"]["failed_count"]:
            break
        time.sleep(.02)
    assert health["recording"] == "degraded"
    assert health["capture"]["failed_count"] >= 1



def test_ipv6_self_targets_reject_and_real_ipv6_gateway_forwards(server):
    from support.upstream import FakeUpstream
    token=server.exchange()["ui_token"]
    for host in ("::1","::ffff:127.0.0.1","::ffff:0.0.0.0"):
        response=command(server,"/api/ui/lines",{"upstream_url":f"http://[{host}]:{server.ready['port']}"},token)
        assert response.json()["error"]["code"] == "self_target"
    with FakeUpstream(host="::1") as upstream:
        selected=line(server,upstream.url,token)
        assert selected["provider_hint"] == "ipv6"
        assert start(server,[selected["line_id"]],token).status_code == 200
        with httpx.Client(trust_env=False,timeout=5) as client:
            result=client.post(selected["proxy_url"]+"/v1/messages",json={"model":"synthetic","messages":[]})
        assert result.status_code == 200
        assert upstream.received.get(timeout=2)["target"] == "/v1/messages"
