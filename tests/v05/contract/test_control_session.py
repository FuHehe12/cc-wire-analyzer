"""A0-04: authenticated local exchange, input/origin checks and revocation."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import time

import pytest

pytestmark = pytest.mark.contract


@pytest.mark.parametrize("test_endpoint", [False, True])
def test_exchange_heartbeat_and_idempotent_detach(server, test_endpoint):
    before = server.request("GET", "/api/runtime").json()["data"]["runtime_revision"]
    session = server.exchange(test_endpoint=test_endpoint)
    expires = datetime.fromisoformat(session["expires_at"].replace("Z", "+00:00"))
    assert 1700 < (expires - datetime.now(timezone.utc)).total_seconds() <= 1800
    headers = {"X-CCWA-UI-Token": session["ui_token"], "Origin": server.url}
    heartbeat = server.request("POST", "/internal/ui-session/heartbeat", headers=headers, json={})
    assert heartbeat.status_code == 200
    assert heartbeat.json()["control_session_id"] == session["control_session_id"]
    for _ in range(2):
        detached = server.request("POST", "/internal/ui-session/detach", headers=headers, json={})
        assert detached.status_code == 200 and detached.json()["detached"] is True
    assert server.request("POST", "/internal/ui-session/heartbeat", headers=headers, json={}).status_code == 403
    state = server.request("GET", "/api/runtime").json()["data"]
    assert state["runtime_revision"] > before and state["mode"] == "serve"
    public = json.dumps(state)
    assert session["ui_token"] not in public
    assert server.credentials()["credential"] not in public


def test_production_does_not_publish_the_test_exchange(serve_factory):
    server = serve_factory(test_mode=False)
    assert server.request("POST", "/internal/test/ui-session", json=server.credentials()).status_code == 404
    assert server.exchange(test_endpoint=False)["ui_token"]


@pytest.mark.parametrize("field", ["instance_id", "boot_id", "credential"])
def test_wrong_identity_or_credential_is_rejected_without_echo(server, field):
    body = server.credentials() | {field: "secret-bad-fixture-value"}
    response = server.request("POST", "/internal/test/ui-session", json=body)
    assert response.status_code == 403
    assert "secret-bad-fixture-value" not in response.text


@pytest.mark.parametrize("headers", [
    {"Origin": "http://evil.invalid"}, {"Origin": "null"},
    {"Host": "evil.invalid"}, {"Host": "localhost.evil.invalid"},
    {"Host": "127.0.0.1:1"},
])
def test_host_and_origin_guard_applies_even_with_correct_credentials(server, headers):
    response = server.request("POST", "/internal/ui-session", json=server.credentials(), headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "origin_denied"
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("body", [[], None, {"credential": "only-one-field"}, {"extra": True}])
def test_exchange_requires_exact_object_fields(server, body):
    response = server.request("POST", "/internal/test/ui-session", content=json.dumps(body),
                              headers={"Content-Type": "application/json"})
    assert response.status_code == 400


def test_content_type_query_and_oversize_are_rejected(server):
    assert server.request("POST", "/internal/test/ui-session", content="{}").status_code == 400
    assert server.request("POST", "/internal/test/ui-session?credential=no", json=server.credentials()).status_code == 400
    assert server.request("POST", "/internal/test/ui-session", content="{" + "x" * 65536,
                          headers={"Content-Type": "application/json"}).status_code == 413


def test_missing_duplicate_or_foreign_token_cannot_detach_another_session(server):
    session = server.exchange()
    endpoint = "/internal/ui-session/detach"
    assert server.request("POST", endpoint, json={}).status_code == 403
    repeated = [("X-CCWA-UI-Token", session["ui_token"]), ("X-CCWA-UI-Token", session["ui_token"])]
    assert server.request("POST", endpoint, json={}, headers=repeated).status_code == 403
    assert server.request("POST", endpoint, json={"control_session_id": session["control_session_id"]},
                          headers={"X-CCWA-UI-Token": session["ui_token"]}).status_code == 400
    assert server.request("POST", "/internal/ui-session/heartbeat", json={},
                          headers={"X-CCWA-UI-Token": session["ui_token"]}).status_code == 200


def test_real_21_second_heartbeat_loss_revokes_session(server):
    session = server.exchange()
    deadline = time.monotonic() + 21
    time.sleep(max(0, deadline - time.monotonic()))
    response = server.request("POST", "/internal/ui-session/heartbeat", json={},
                              headers={"X-CCWA-UI-Token": session["ui_token"]})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "capability_required"
    assert server.request("GET", "/api/runtime").json()["data"]["state"] == "serving"
    assert server.exchange()["control_session_id"] != session["control_session_id"]


@pytest.mark.skipif(os.name != "nt", reason="Windows DACL inspection; other platforms need their own permission test")
def test_control_file_dacl_has_only_current_user_access(server, isolated_env):
    # Read the actual file ACL. This does NOT impersonate another Windows user.
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$acl = Get-Acl -LiteralPath $env:CCWA_ACL_TEST_PATH
$rules = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]) | ForEach-Object {
    [pscustomobject]@{sid=$_.IdentityReference.Value; type=$_.AccessControlType.ToString(); inherited=$_.IsInherited}
})
[pscustomobject]@{
    user=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    protected=$acl.AreAccessRulesProtected
    access=$rules
} | ConvertTo-Json -Compress -Depth 4
"""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
                            env=isolated_env.env | {
                                "CCWA_ACL_TEST_PATH": str(isolated_env.home / "control.json"),
                                # The caller may run PowerShell 7; its module path
                                # must not shadow Windows PowerShell 5.1 modules.
                                "PSModulePath": str(powershell.parent / "Modules"),
                            },
                            capture_output=True, text=True, encoding="utf-8", timeout=8,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    assert result.returncode == 0, result.stderr
    acl = json.loads(result.stdout)
    assert acl["protected"] is True
    assert acl["access"] == [{"sid": acl["user"], "type": "Allow", "inherited": False}]
