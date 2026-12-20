"""Client health/history and ownership recovery use only synthetic configuration."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time

import httpx
import pytest

from support.permissions import permissions

from test_capture_http import command, line, runtime
from test_query_http import eventually


def test_client_reads_and_local_history_restore_do_not_expose_credentials(server, isolated_env):
    response = server.request("GET", "/api/clients")
    assert response.status_code == 200, response.text
    assert not any(item["installed"] for item in response.json()["data"]["items"])
    health = server.request("GET", "/api/clients/claude/health")
    assert health.status_code == 200, health.text
    report = health.json()["data"]
    assert report["coverage"]["authentication"] == "unknown"
    assert report["scope"] == "local_configuration"
    unsupported = server.request("GET", "/api/clients/dsh/health").json()["data"]
    assert unsupported["capability"] == "unsupported_checks"
    end = time.monotonic()+5
    items = []
    while not items and time.monotonic() < end:
        items = server.request("GET", "/api/clients/claude/upstream-history").json()["data"]["items"]
        time.sleep(.05)
    assert len(items) == 1 and items[0]["fields"] == []
    assert not items[0]["credential_configured"]
    assert server.request("GET", "/api/ui/directories").status_code == 403
    restored = command(server, "/api/clients/claude/restore", {"history_id": items[0]["history_id"],
        "expected_revision": report["observed_config_revision"]})
    assert restored.status_code == 200, restored.text
    assert restored.json()["data"]["status"] == "already_restored"
    isolated_env.assert_untouched()


@pytest.mark.parametrize("occupied_previous_port", [False, True], ids=["same-port", "port-reassigned"])
def test_force_kill_interrupts_connection_then_restart_restores_owned_config(server, serve_factory, fake_upstream, isolated_env, occupied_previous_port):
    path = Path(isolated_env.env["CCWA_V05_CLAUDE_SETTINGS"])
    original = path.read_bytes()
    original_permissions = permissions(path)
    token = server.exchange()["ui_token"]
    selected = command(server, "/api/ui/lines", {"upstream_url": fake_upstream.url,
        "origin_kind": "takeover", "client": "claude"}, token).json()["data"]
    began = command(server, "/api/recording/start", {"mode": "takeover", "line_ids": [selected["line_id"]],
        "expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
    assert began.status_code == 200, began.text
    assert json.loads(path.read_bytes())["env"]["ANTHROPIC_BASE_URL"] == selected["proxy_url"]
    assert permissions(path) == original_permissions
    def request():
        with httpx.Client(trust_env=False, timeout=5) as client:
            return client.post(selected["proxy_url"]+"/v1/messages", json={"stream": True, "messages": []},
                headers={"X-Fixture-Mode": "infinite"})
    with ThreadPoolExecutor(max_workers=1) as executor:
        deadline = time.monotonic()+5
        pending = executor.submit(request)
        assert fake_upstream.first_sent.wait(5)
        # A network write can precede the asynchronous recorder's first
        # commit. Crash a live stream with a known durable exchange.
        active = eventually(server, "/api/steps?limit=1", lambda page: bool(page["data"]["items"]),
                            timeout=deadline-time.monotonic())["data"]["items"][0]
        assert active["capture_state"] == "recording"
        assert not pending.done()
        server.finish()
        with pytest.raises(httpx.HTTPError):
            pending.result(timeout=6)
    assert json.loads(path.read_bytes())["env"]["ANTHROPIC_BASE_URL"] == selected["proxy_url"]
    if occupied_previous_port:
        from support.environment import IsolatedEnvironment
        other_environment = IsolatedEnvironment.create(isolated_env.root/"other-instance")
        other = serve_factory(isolated=other_environment, port=server.ready["port"])
        assert other.ready["port"] == server.ready["port"]
    restarted = serve_factory(port=server.ready["port"])
    assert path.read_bytes() == original
    assert permissions(path) == original_permissions
    assert runtime(restarted)["previous_exit"]["reason"] == "unclean"
    assert runtime(restarted)["recording_sessions"] == []
    page = eventually(restarted, "/api/steps?limit=5", lambda value: bool(value["data"]["items"]))
    assert page["data"]["items"][0]["step_id"] == active["step_id"]
    assert page["data"]["items"][0]["capture_state"] == "partial"
    fresh_token = restarted.exchange()["ui_token"]
    active = restarted.request("GET", "/api/ui/lines", headers={"X-CCWA-UI-Token": fresh_token}).json()["data"]["items"]
    restored = next(item for item in active if item["line_id"] == selected["line_id"])
    if occupied_previous_port:
        assert restarted.ready["port"] != server.ready["port"]
        assert restored["proxy_url"] != selected["proxy_url"]
    else:
        assert restarted.ready["port"] == server.ready["port"]
        assert restored["proxy_url"] == selected["proxy_url"]
    with httpx.Client(trust_env=False, timeout=5) as client:
        if occupied_previous_port:
            # The previous port now belongs to another verified, isolated service.
            assert client.post(selected["proxy_url"]+"/v1/messages", json={"messages": []}).status_code == 404
        reply = client.post(restored["proxy_url"]+"/v1/messages", json={"messages": []})
        assert reply.status_code == 200


def test_saved_autostart_is_consumed_on_service_restart(server, serve_factory, fake_upstream):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    settings = server.request("GET", "/api/ui/config", headers={"X-CCWA-UI-Token": token}).json()["data"]
    saved = command(server, "/api/ui/config", {"expected_revision": settings["revision"], "changes": {
        "recording": {"auto_start": True, "default_mode": "manual", "line_ids": [selected["line_id"]]}}}, token)
    assert saved.status_code == 200, saved.text
    assert runtime(server)["recording_state"] == "stopped"
    server.finish(graceful=True)
    restarted = serve_factory(port=server.ready["port"])
    until = time.monotonic()+5
    state = runtime(restarted)
    while state["recording_state"] != "recording" and time.monotonic() < until:
        time.sleep(.1)
        state = runtime(restarted)
    assert state["recording_state"] == "recording", state
    assert state["recording_sessions"][0]["control_session_id"] == "service:"+state["boot_id"]
    fresh = restarted.exchange()
    restarted.request("POST", "/internal/ui-session/detach", json={}, headers={"X-CCWA-UI-Token": fresh["ui_token"]})
    assert runtime(restarted)["recording_state"] == "recording"


def test_partial_external_json_is_retried_without_manual_stop(server, fake_upstream, isolated_env):
    path = Path(isolated_env.env["CCWA_V05_CLAUDE_SETTINGS"])
    original = path.read_bytes()
    token = server.exchange()["ui_token"]
    selected = command(server, "/api/ui/lines", {"upstream_url": fake_upstream.url,
        "origin_kind": "takeover", "client": "claude"}, token).json()["data"]
    def begin():
        return command(server, "/api/recording/start", {"mode": "takeover", "line_ids": [selected["line_id"]],
            "expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
    assert begin().status_code == 200
    owned = path.read_bytes()
    try:
        path.write_bytes(b'{"env":')
        try:
            until = time.monotonic() + 8
            state = runtime(server)
            while state["recording_state"] != "stopped" and time.monotonic() < until:
                time.sleep(.1)
                state = runtime(server)
            assert state["recording_state"] == "stopped"
            pending = state["health"]["restore"]
            assert pending["status"] == "retry_required" and pending["lease_id"]
            assert (isolated_env.home / "takeover/lease.json").exists()
        finally:
            # Complete only this simulated editor's unfinished write.
            if path.read_bytes() == b'{"env":':
                path.write_bytes(owned)
        # Reading during ReplaceFileW can race both replacement and lease cleanup.
        until = time.monotonic() + 8
        result = runtime(server)["health"]["restore"]
        while result["status"] == "retry_required" and time.monotonic() < until:
            time.sleep(.1)
            result = runtime(server)["health"]["restore"]
        assert result["status"] == "restored" and result["lease_id"] == pending["lease_id"], result
        assert path.read_bytes() == original
        assert not (isolated_env.home / "takeover/lease.json").exists()
        response = begin()
        assert response.status_code == 200, response.text
    finally:
        server.request("POST", "/internal/ui-session/detach", json={}, headers={"X-CCWA-UI-Token": token})
