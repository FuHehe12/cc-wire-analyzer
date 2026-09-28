"""Real os._exit rename windows and native process identities, isolated bytes only."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest

from ccwa.app.update_journal import InstallJournal
from ccwa.app.update_install import recover_files
from ccwa.app.update_process import ProcessIdentity, descendant, stop_record


@pytest.mark.parametrize("crash", ["staged", "old_saved", "new_replaced", "failed_saved", "old_restored"])
def test_abrupt_exit_in_each_replace_or_rollback_window_is_recoverable(tmp_path, crash):
    home = tmp_path/"home"
    root = home/"updates"
    root.mkdir(parents=True)
    target = tmp_path/"synthetic.exe"
    target.write_bytes(b"old synthetic application")
    identity, ticket = str(uuid4()), str(uuid4())
    source = root/(identity+".verified")
    source.write_bytes(b"new synthetic application")
    plan = {"ticket": ticket, "boot_id": "old-boot", "download_id": identity, "target": str(target),
        "platform": "win32", "version": "9.1.0", "previous_version": "9.0.0",
        "target_sha256": hashlib.sha256(target.read_bytes()).hexdigest(), "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
    (root/"install.json").write_text(json.dumps(plan))
    code = """
import os, sys
from pathlib import Path
from ccwa.app.update_install import install_plan, recover_files
from ccwa.app.update_journal import InstallJournal
home, ticket, crash = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
journal = InstallJournal(home, ticket)
def fault(phase):
    if phase == crash:
        os._exit(77)
install_plan(home, ticket, 'old-boot', executable=journal.target, platform='win32', frozen=True,
    journal=journal, fault=fault)
recover_files(journal, fault=fault)
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[3]/"src"))
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    result = subprocess.run([sys.executable, "-c", code, str(home), ticket, crash], env=env,
        capture_output=True, timeout=30, **kwargs)
    assert result.returncode == 77, result.stderr.decode(errors="replace")
    journal = InstallJournal(home, ticket)
    recover_files(journal)
    assert target.read_bytes() == b"old synthetic application"
    assert journal.state["phase"] == "restarting_old"
    recover_files(journal)  # Recovery itself is idempotent.
    assert target.read_bytes() == b"old synthetic application"


def test_creation_identity_prevents_signalling_stale_pid_then_stops_owned_child():
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
    identity = ProcessIdentity(process.pid)
    try:
        assert not identity.exited()
        assert descendant(process.pid, os.getpid())
        record = identity.record()
        stop_record({**record, "created": "not-the-current-creation-identity"})
        assert process.poll() is None
        stop_record(record)
        process.wait(timeout=5)
        assert identity.exited()
    finally:
        identity.close()
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
