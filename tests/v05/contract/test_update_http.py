"""Read-only update status and idle replacement gate never contact real releases."""
import json
from uuid import uuid4

import pytest

from test_capture_http import command, line, runtime


@pytest.mark.parametrize('phase', ['completed', 'rolled_back', 'aborted'])
def test_terminal_cleanup_recovery_is_private_idempotent_and_keeps_evidence(server, isolated_env, phase):
    root = isolated_env.home / 'updates'
    before = json.dumps({'ticket': str(uuid4()), 'phase': phase, 'error': None,
                         'cleanup_error': 'update_plan_missing'}).encode()
    (root / 'install-state.json').write_bytes(before)
    body = {'expected_install_error': 'update_plan_missing'}
    assert command(server, '/api/ui/update/acknowledge', body).status_code == 403
    token = server.exchange()['ui_token']
    status = server.request('GET', '/api/ui/update', headers={'X-CCWA-UI-Token': token}).json()['data']
    assert status['install_phase'] == phase and status['recovery_required'] and not status['can_apply']
    stale = command(server, '/api/ui/update/acknowledge', {'expected_install_error': 'outdated'}, token)
    assert stale.status_code == 409 and stale.json()['error']['code'] == 'revision_conflict'
    key = str(uuid4())
    first = command(server, '/api/ui/update/acknowledge', body, token, key)
    assert first.status_code == 200, first.text
    assert not first.json()['data']['recovery_required']
    repeated = command(server, '/api/ui/update/acknowledge', body, token, key)
    assert repeated.json()['data'] == first.json()['data']
    archives = list(root.glob('recovery-*/install-state.json'))
    assert len(archives) == 1 and archives[0].read_bytes() == before


def test_acknowledge_failed_recovery_is_private_and_preserves_evidence(server, isolated_env):
    import json
    root = isolated_env.home/"updates"
    (root/"install-state.json").write_text(json.dumps({"ticket":str(uuid4()),"phase":"recovery_required","error":"update_backup_invalid"}))
    body = {"expected_install_error":"update_backup_invalid"}
    assert command(server,"/api/ui/update/acknowledge",body).status_code == 403
    token = server.exchange()["ui_token"]
    key = str(uuid4())
    first = command(server,"/api/ui/update/acknowledge",body,token,key)
    assert first.status_code == 200, first.text
    assert not first.json()["data"]["recovery_required"]
    repeated = command(server,"/api/ui/update/acknowledge",body,token,key)
    assert repeated.json()["data"] == first.json()["data"]
    assert len(list(root.glob("recovery-*/install-state.json"))) == 1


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
