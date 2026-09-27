"""Actual isolated service/model round-trip, without paid or external calls."""
import json
import time
from uuid import uuid4
import pytest

from test_capture_http import command


@pytest.mark.parametrize("protocol", ["messages", "chat", "responses"])
def test_model_draft_test_is_ui_only_and_never_saves_secret(server, fake_upstream, protocol):
    profile_id = str(uuid4())
    body = {"profile_id": profile_id, "draft_override": {"protocol": protocol, "model": "synthetic",
        "base_url": fake_upstream.url, "secret_action": "replace", "secret": "model-draft-private-123"}}
    assert command(server, "/api/ui/model/test", body).status_code == 403
    token = server.exchange()["ui_token"]
    headers = {"X-CCWA-UI-Token": token}
    response = command(server, "/api/ui/model/test", body, token)
    assert response.status_code == 202, response.text
    job_id = response.json()["data"]["job_id"]
    until = time.monotonic()+8
    while time.monotonic() < until:
        response = server.request("GET", f"/api/jobs/{job_id}", headers=headers)
        value = response.json()["data"]
        if value["state"] in ("succeeded", "failed"):
            break
        time.sleep(.05)
    assert value["state"] == "succeeded", value
    assert server.request("GET", f"/api/ui/model/results/{job_id}").status_code == 403
    result = server.request("GET", f"/api/ui/model/results/{job_id}", headers=headers)
    assert result.status_code == 200, result.text
    assert result.json()["data"]["result"]["completeness"] == "complete"
    upstream = fake_upstream.received.get(timeout=1)
    headers_sent = {key.lower(): value for key, value in upstream["headers"]}
    assert headers_sent["x-api-key" if protocol == "messages" else "authorization"].endswith("model-draft-private-123")
    assert json.loads(upstream["body"])["model"] == "synthetic"
    settings = server.request("GET", "/api/ui/config", headers=headers).json()["data"]
    assert settings["model_profiles"] == []
    for path in server.isolated.home.glob("*.sqlite*"):
        assert b"model-draft-private-123" not in path.read_bytes()
    catalog = server.request("GET", "/api/ui/storage/catalog", headers=headers)
    assert catalog.status_code == 200 and catalog.json()["data"]["days"] == []
