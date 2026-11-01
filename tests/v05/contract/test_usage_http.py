"""HTTP records supported names, never malicious names, values or returned bodies."""
import json
import time

from test_capture_http import command, runtime


def test_usage_http_privacy_and_registry_metadata(server):
    token = server.exchange()["ui_token"]
    headers = {"X-CCWA-UI-Token": token}
    secret = "SyntheticPrivateValueAbCdEf123456"
    assert server.request("GET", "/api/runtime", params={secret: secret}).status_code == 400
    assert server.request("GET", "/api/ai-guide", params={"topic": secret}).status_code == 404
    deadline = time.monotonic()+3
    while time.monotonic() < deadline:
        response = server.request("GET", "/api/ui/usage", headers=headers)
        assert response.status_code == 200, response.text
        view = response.json()["data"]
        if any(item["status"] == 400 for item in view["recent"]):
            break
    assert secret not in json.dumps(view)
    assert all("ui." not in item["operation_id"] for item in view["recent"])
    invalid = next(item for item in view["recent"] if item["status"] == 400)
    assert invalid["parameter_names"] == ["<unknown>"]
    assert any(row["signal"] == "unsupported_parameter" for row in view["suggestions"])
    guide = server.request("GET", "/api/ai-guide", params={"topic": "ui.upload"}).json()["data"]
    operation = guide["operations"][0]
    assert operation["request_media_type"] == "application/octet-stream"
    assert operation["input_headers"]["filename"] == "X-Filename"
    assert operation["examples"][0]["headers"]["Content-Range"] == "bytes 0-6/7"
    # Finish every request and drain the usage writer before scanning its
    # database and any remaining sidecars, which may vanish while it is live.
    for _ in range(4):
        stopped = command(server, "/api/ui/service/stop", {
            "expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
        if stopped.status_code != 409 or stopped.json()["error"]["code"] != "revision_conflict":
            break  # Background state may advance after the runtime GET.
    assert stopped.status_code == 200, stopped.text
    assert server.process.wait(timeout=8) == 0, server.stderr_lines
    paths = tuple(server.isolated.home.glob("usage.sqlite*"))
    assert server.isolated.home / "usage.sqlite" in paths
    assert all(secret.encode() not in file.read_bytes() for file in paths)
