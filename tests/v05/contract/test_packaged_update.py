"""Opt-in Windows EXE recovery chain, including a real loaded native window.

CCWA_TEST_OLD_EXE/NEW_EXE are local acceptance builds. Optional
CCWA_TEST_OLD_VERSION/NEW_VERSION identify semantic versions (default 0.0.1/0.0.2).
The checked download is staged locally; this does not test GitHub delivery,
normal-window install clicks, or macOS. The apply bridge substitutes only frozen
identity/executable; all process/readiness boundaries use actual packaged programs.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import pytest

from ccwa.app.config import load_config
from ccwa.app.desktop_session import DesktopSession
from ccwa.app.desktop_update import NativeInstall
from ccwa.app.files import HomeLock, current_user_sid, read_json, write_json
from ccwa.app.update_cleanup import cleanup_terminal
from ccwa.app.update_journal import InstallJournal
from ccwa.app.updates import file_digest


@pytest.mark.parametrize("entry", ["prepared", "apply", "completed_cleanup_missing", "completed_cleanup_invalid",
                                   "version_mismatch"])
@pytest.mark.manual
@pytest.mark.skipif(os.name != "nt", reason="Windows packaged process acceptance")
def test_packaged_update_runs_supervisor_worker_and_window(isolated_env, entry):
    values = [os.environ.get(name) for name in ("CCWA_TEST_OLD_EXE", "CCWA_TEST_NEW_EXE")]
    if not all(values):
        pytest.skip("Supply two explicitly built Windows acceptance executables")
    old, new = (Path(value).resolve(strict=True) for value in values)
    old_version = os.environ.get('CCWA_TEST_OLD_VERSION', '0.0.1')
    new_version = os.environ.get('CCWA_TEST_NEW_VERSION', '0.0.2')
    fixture = isolated_env
    target = fixture.root/"application.exe"
    shutil.copy2(old, target)
    root = fixture.home/"updates"
    root.mkdir()
    identity = str(uuid4())
    staged = root/(identity+".verified")
    shutil.copy2(new, staged)
    expected = file_digest(new)
    rollback = entry == "version_mismatch"
    advertised = f"{int(new_version.split('.')[0])+1}.0.0" if rollback else new_version
    write_json(root/"verified.json", {"download_id":identity, "version":advertised, "platform":"win32",
        "sha256":expected, "asset":{"name":"isolated-acceptance.exe", "size":new.stat().st_size}}, current_user_sid())
    if entry.startswith('completed_cleanup_'):
        write_json(root/'install-state.json', {'format': 1, 'ticket': str(uuid4()),
            'phase': 'completed', 'error': None, 'history': []}, current_user_sid())
        if entry.endswith('invalid'):
            (root/'install.json').write_bytes(b'{invalid completed plan')
    config = load_config(fixture.env, user_home=fixture.root/"user", temp_home=fixture.root.parent)
    processes, session, journal = [], None, None
    with (fixture.root/"native.stdout").open("wb") as out, (fixture.root/"native.stderr").open("wb") as err:
        options = {"env":fixture.env, "cwd":fixture.root, "stdin":subprocess.DEVNULL,
            "stdout":out, "stderr":err, "creationflags":subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
        try:
            process = subprocess.Popen([str(target), "serve"], **options)
            processes.append(process)
            deadline = time.monotonic()+40
            with httpx.Client(trust_env=False, timeout=3) as client:
                while time.monotonic() < deadline:
                    runtime = read_json(fixture.home/"runtime.json")
                    if runtime:
                        break
                    assert process.poll() is None, (fixture.root/"native.stderr").read_text(errors="replace")
                    time.sleep(.1)
                assert runtime and runtime["version"] == old_version
                if entry != "apply":
                    session = DesktopSession(config, runtime).start()
                    token = session.bootstrap(session.origin+"/v05/?desktop=1")["ui_token"]
                    if entry.startswith('completed_cleanup_'):
                        headers = {'X-CCWA-UI-Token': token}
                        state = client.get(session.origin+'/api/runtime').json()['data']
                        refused = client.post(session.origin+'/api/ui/update/prepare',
                            json={'download_id': identity, 'expected_runtime_revision': state['runtime_revision']},
                            headers=headers | {'Idempotency-Key': str(uuid4())})
                        assert refused.status_code == 409 and refused.json()['error']['code'] == 'busy', refused.text
                        status = client.get(session.origin+'/api/ui/update', headers=headers).json()['data']
                        assert status['install_phase'] == 'completed' and status['recovery_required'] and not status['can_apply']
                        before = (root/'install-state.json').read_bytes()
                        retained_hash = file_digest(target)
                        acknowledged = client.post(session.origin+'/api/ui/update/acknowledge',
                            json={'expected_install_error': status['install_error']},
                            headers=headers | {'Idempotency-Key': str(uuid4())})
                        assert acknowledged.status_code == 200, acknowledged.text
                        assert acknowledged.json()['data']['can_apply'] and not acknowledged.json()['data']['recovery_required']
                        archived, = root.glob('recovery-*/install-state.json')
                        assert archived.read_bytes() == before and file_digest(target) == retained_hash
                        if entry.endswith('invalid'):
                            assert (archived.parent/'install.json').read_bytes() == b'{invalid completed plan'
                    for _ in range(40):
                        state = client.get(session.origin+"/api/runtime").json()["data"]
                        reply = client.post(session.origin+"/api/ui/update/prepare", json={"download_id":identity,
                            "expected_runtime_revision":state["runtime_revision"]},
                            headers={"X-CCWA-UI-Token":token, "Idempotency-Key":str(uuid4())})
                        if reply.status_code == 200:
                            break
                        assert reply.json()["error"]["code"] == "busy", reply.text
                        time.sleep(.2)
                    assert reply.status_code == 200, reply.text
                    ticket = reply.json()["data"]["ticket"]
                    journal = InstallJournal(fixture.home, ticket)
                    assert journal.plan["target"] == str(target)
                    assert process.wait(timeout=20) == 0
                    session.service_stopped()
                    session = None
                    # Real recovery entry creates the copied helper and native PID
                    # witness, launches supervisor/worker, then exits its old image.
                    started = time.monotonic()
                    recovery = subprocess.Popen([str(target)], **options)
                    processes.append(recovery)
                else:
                    started = time.monotonic()
                    support = Path(__file__).resolve().parents[1]/"support"/"packaged_apply.py"
                    source = Path(__file__).resolve().parents[3]/"src"
                    recovery = subprocess.Popen([sys.executable, str(support), str(target), str(fixture.root), identity, str(source)], **options)
                    processes.append(recovery)
                    deadline = time.monotonic()+45
                    while time.monotonic() < deadline:
                        plan = read_json(root/"install.json")
                        if plan:
                            break
                        assert recovery.poll() is None
                        time.sleep(.1)
                    assert plan
                    ticket = plan["ticket"]
                    journal = InstallJournal(fixture.home, ticket)
                observations = []
                deadline = started+120
                while time.monotonic() < deadline:
                    state = journal.refresh()
                    phase = state["phase"]
                    if not observations or observations[-1]["phase"] != phase:
                        observations.append({"phase":phase,"seconds":round(time.monotonic()-started,3)})
                    if phase in {"completed", "rolled_back", "recovery_required"}:
                        break
                    time.sleep(.05)
                print(json.dumps({"native_update_phases":observations, "failure_context":state.get("failure_context")}, ensure_ascii=False))
                assert state["phase"] == ("rolled_back" if rollback else "completed"), state
                if rollback:
                    assert state["error"] == "updated_version_mismatch"
                assert file_digest(target) == (file_digest(old) if rollback else expected)
                ready = read_json(root/("gui-ready-"+ticket+".json"))
                assert ready and ready["process"] == state["gui_process"]
                current = read_json(fixture.home/"runtime.json")
                assert current["boot_id"] != runtime["boot_id"]
                assert current["version"] == (old_version if rollback else new_version)
                assert not (fixture.root / "user" / ".cc-wire-analyzer-v05").exists()
                assert not (fixture.root / "user" / ".cc-wire-analyzer-instances").exists()
                assert client.get(f"http://127.0.0.1:{current['port']}/api/runtime").status_code == 200
                assert recovery.wait(timeout=20) == 0
                if entry == "apply":
                    applied = read_json(fixture.root/"apply-result.json")
                    assert applied and applied["result"].get("scheduled") and not applied["result"].get("rolled_back")
                    assert state.get("worker_ready")
                    print(json.dumps({"production_apply_handshake":applied}))
                deadline = time.monotonic()+20
                while not cleanup_terminal(fixture.home) and time.monotonic() < deadline:
                    time.sleep(.1)
                assert journal.refresh().get("helper_cleaned")
                assert not Path(state["helper"]["path"]).exists()
                assert not journal.sibling("old").exists()
                fixture.assert_untouched()
        finally:
            if session:
                session.close()
            if journal:
                deadline = time.monotonic()+25
                while time.monotonic() < deadline:
                    supervisor = HomeLock(root/"install-supervisor.lock")
                    worker = HomeLock(root/"install-worker.lock")
                    try:
                        if supervisor.acquire() and worker.acquire():
                            break
                    finally:
                        worker.close()
                        supervisor.close()
                    time.sleep(.1)
                journal.refresh()
                NativeInstall(config, journal).stop_owned()
            for child in processes:
                if child.poll() is None:
                    # Only this test's retained parent; includes onefile children.
                    subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"],
                        capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)
                child.wait(timeout=20)
            # Onefile bootloaders can retain image mappings briefly after the
            # worker releases its application lock. Wait before fixture removal.
            paths = [target]
            if journal and journal.state.get("helper"):
                paths.append(Path(journal.state["helper"]["path"]))
            for path in paths:
                deadline = time.monotonic()+15
                while path.exists():
                    try:
                        with path.open("r+b"):
                            break
                    except PermissionError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.1)
