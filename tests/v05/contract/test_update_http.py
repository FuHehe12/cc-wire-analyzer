"""Read-only update status and idle replacement gate never contact real releases."""
from uuid import uuid4

from test_capture_http import command, line, runtime


def test_update_status_is_private_and_source_cannot_replace(server):
    assert server.request("GET", "/api/ui/update").status_code == 403
    token = server.exchange()["ui_token"]
    status = server.request("GET", "/api/ui/update", headers={"X-CCWA-UI-Token": token})
    assert status.status_code == 200, status.text
    assert status.json()["data"]["phase"] == "idle"
    assert status.json()["data"]["apply_reason"] == "source_run"
    assert status.json()["data"]["install_phase"] is None
    assert status.json()["data"]["install_error"] is None
    assert status.json()["data"]["recovery_required"] is False
    prepared = command(server, "/api/ui/update/prepare", {"download_id": str(uuid4()),
        "expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
    assert prepared.status_code == 409, prepared.text
    assert prepared.json()["error"]["code"] == "capability_unavailable"
    assert runtime(server)["state"] == "serving"


def test_recording_prevents_update_without_stopping_capture(server, fake_upstream):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    listing = server.request("GET", "/api/ui/lines", headers={"X-CCWA-UI-Token":token})
    assert listing.status_code == 200 and listing.json()["data"]["items"][0]["line_id"] == selected["line_id"]
    started = command(server, "/api/recording/start", {"mode": "manual", "line_ids": [selected["line_id"]],
        "expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
    assert started.status_code == 200, started.text
    reply = command(server, "/api/ui/update/prepare", {"download_id": str(uuid4()),
        "expected_runtime_revision": runtime(server)["runtime_revision"]}, token)
    assert reply.status_code == 409 and reply.json()["error"]["code"] == "recording_active"
    assert runtime(server)["recording_state"] == "recording"
