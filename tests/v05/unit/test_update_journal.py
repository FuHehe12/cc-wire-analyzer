"""Install journal ownership and durability under independent process failure."""
import json
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

import pytest

from ccwa.app import update_journal
from ccwa.app.update_cleanup import cleanup_terminal
from ccwa.app.update_journal import InstallJournal, begin_install, fail_pending, install_locks
from ccwa.core.errors import AppError
from test_update_transaction import install_fixture


@pytest.mark.parametrize("change", ["ticket", "phase", "plan"])
def test_delayed_writer_cannot_change_replaced_state_or_plan(install_fixture, change):
    config, journal, _, _ = install_fixture
    stale = InstallJournal(config.home, journal.ticket, sid="synthetic")
    if change == "ticket":
        journal.path.write_text(json.dumps(journal.state | {"ticket": str(uuid4())}))
    elif change == "phase":
        journal.mark("waiting_service")
    else:
        (journal.root/"install.json").write_text(json.dumps(journal.plan | {"target_sha256": "changed"}))
    saved = journal.path.read_bytes()
    with pytest.raises(AppError) as error:
        stale.mark("rolled_back")
    assert error.value.code == "revision_conflict"
    assert fail_pending(config.home, stale.state, "synthetic", plan=stale.plan) is False
    assert journal.path.read_bytes() == saved
    assert stale.state["phase"] == "prepared"


def test_failed_write_never_advances_in_memory_or_on_retry(install_fixture, monkeypatch):
    _, journal, _, _ = install_fixture
    before = json.loads(journal.path.read_bytes())
    def fail(*args):
        raise OSError("synthetic disk full")
    with monkeypatch.context() as patch:
        patch.setattr(update_journal, "write_json", fail)
        with pytest.raises(OSError):
            journal.mark("completed", worker_ready=True)
    assert journal.state == before == json.loads(journal.path.read_bytes())
    journal.mark("waiting_gui")
    assert [item["phase"] for item in journal.refresh()["history"]] == ["prepared", "waiting_gui"]


_CHILD = """
import os, sys, time
from pathlib import Path
from ccwa.app.update_journal import InstallJournal, install_lock

home, ticket, role, flag = sys.argv[1:]
journal = InstallJournal(Path(home), ticket)
lock = install_lock(journal.root, worker=role == "worker")
if not lock.acquire():
    sys.exit(2)
if role == "worker":
    journal.mark("waiting_service", worker_ready=True)
Path(flag).touch()
deadline = time.monotonic()+30
while Path(flag).exists() and time.monotonic() < deadline:
    time.sleep(.02)
os._exit(79)
"""


@pytest.mark.parametrize("role,reason", [
    ("supervisor", "update_helper_start_pending"), ("worker", "update_worker_active")])
def test_process_death_releases_ownership_and_preserves_durable_phase(
        isolated_env, install_fixture, role, reason):
    config, journal, old, _ = install_fixture
    before = journal.state
    marker = isolated_env.home/"ready"
    env = isolated_env.env | {"PYTHONPATH": str(Path(__file__).resolve().parents[3]/"src")}
    with subprocess.Popen([sys.executable, "-B", "-c", _CHILD, str(config.home), journal.ticket,
            role, str(marker)], cwd=isolated_env.home, env=env) as child:
        try:
            deadline = monotonic()+15
            while not marker.exists() and child.poll() is None and monotonic() < deadline:
                sleep(.02)
            assert marker.exists() and child.poll() is None
            saved = journal.path.read_bytes()
            with install_locks(journal.root) as blocked:
                assert blocked == reason
            assert fail_pending(config.home, before, "synthetic") is True
            assert cleanup_terminal(config.home) is False
            with pytest.raises(AppError) as error:
                begin_install(config.home, journal.plan | {"ticket": str(uuid4())}, journal.sid)
            assert error.value.details["reason"] == reason
            assert journal.path.read_bytes() == saved
        finally:
            marker.unlink(missing_ok=True)
            if child.poll() is None:
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
        assert child.returncode == 79
    with install_locks(journal.root) as blocked:
        assert blocked is None
    assert journal.refresh()["phase"] == ("waiting_service" if role == "worker" else "prepared")
    assert fail_pending(config.home, before, "synthetic") is False
    if role == "worker":
        assert journal.path.read_bytes() == saved
    else:
        assert journal.refresh()["phase"] == "recovery_required"
    assert journal.target.read_bytes() == old
