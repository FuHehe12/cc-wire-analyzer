"""Application paths require desktop control and discovery verifies real identities."""
from test_capture_http import command, line, runtime, start


def test_service_stop_requires_capability_revision_and_released_lines(server, fake_upstream, isolated_env):
    path = "/api/ui/service/stop"
    assert command(server, path, {"expected_runtime_revision": runtime(server)["runtime_revision"]}).status_code == 403
    token = server.exchange()["ui_token"]
    assert command(server, path, {"expected_runtime_revision": 0}, token).status_code == 409
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    busy = command(server, path, {"expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "recording_active"
    assert command(server, "/api/recording/stop", {"expected_runtime_revision": runtime(server)["runtime_revision"]}, token).status_code == 200
    busy = command(server, path, {"expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
    assert busy.status_code == 409 and busy.json()["error"]["details"]["reason"] == "release_forwarding_lines_first"
    released = command(server, f"/api/ui/lines/{selected['line_id']}/release", {
        "expected_runtime_revision": runtime(server)["runtime_revision"], "confirm_client_detached": True}, token)
    assert released.status_code == 200, released.text
    for _ in range(4):
        response = command(server, path, {"expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
        if response.status_code != 409 or response.json()["error"]["code"] != "revision_conflict":
            break  # Listener release may advance the revision after the GET.
    assert response.status_code == 200, response.text
    assert response.json()["data"]["state"] == "draining"
    assert response.json()["data"]["boot_id"] == server.ready["boot_id"]
    assert server.process.wait(timeout=8) == 0
    assert not (isolated_env.home/"running.json").exists()
    assert not (isolated_env.home/"runtime.json").exists()


def test_service_stop_does_not_disconnect_another_ui(server):
    token = server.exchange()["ui_token"]
    other = server.exchange()["ui_token"]
    response = command(server, "/api/ui/service/stop", {
        "expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
    assert response.status_code == 409
    assert runtime(server)["state"] == "serving"
    assert server.request("POST", "/internal/ui-session/heartbeat", json={},
        headers={"X-CCWA-UI-Token": other}).status_code == 200


def test_private_paths_and_two_actual_instances(server, serve_factory, isolated_env, tmp_path):
    from support.environment import IsolatedEnvironment
    second = IsolatedEnvironment.create(isolated_env.root/"second")
    second.env["CCWA_V05_DISCOVERY_HOME"] = str(isolated_env.discovery)
    other = serve_factory(isolated=second, test_mode=False)
    assert server.request("GET", "/api/ui/system").status_code == 403
    token = server.exchange()["ui_token"]
    response = server.request("GET", "/api/ui/system", headers={"X-CCWA-UI-Token": token})
    assert response.status_code == 200, response.text
    value = response.json()["data"]
    assert value["home"] == str(isolated_env.home)
    assert len(value["instances"]) == 2 and all(item["status"] == "online" for item in value["instances"])
    assert sum(item["current"] for item in value["instances"]) == 1
    assert "credential" not in response.text and "ui_token" not in response.text
    second.assert_untouched()
