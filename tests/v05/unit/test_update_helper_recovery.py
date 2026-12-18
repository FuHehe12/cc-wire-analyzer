import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ccwa.app import update_helper
from ccwa.app.files import HomeLock
from ccwa.app.update_install import install_plan
from ccwa.app.update_journal import install_status
from test_update_transaction import install_fixture


@pytest.mark.parametrize("damage", ["missing_helper", "changed_helper", "copy_failure", "launch_failure"])
def test_recovery_helper_failure_opens_desktop_repeatedly(install_fixture, monkeypatch, damage):
    config, journal, old, _ = install_fixture
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper.sys, "executable", str(journal.target))
    helper = journal.root / ("helper-"+str(uuid4())+".exe")
    helper.write_bytes(old if damage != "changed_helper" else b"changed")
    journal.mark("replacing", helper={"path": str(helper), "sha256": journal.plan["target_sha256"]})
    if damage == "missing_helper":
        helper.unlink()
    if damage == "copy_failure":
        journal.state.pop("helper")
        journal.mark("replacing")
        monkeypatch.setattr(update_helper, "prepare_helper", lambda config: (_ for _ in ()).throw(OSError("disk full")))
    if damage == "launch_failure":
        monkeypatch.setattr(update_helper, "launch_helper", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("blocked")))
    for _ in range(3):
        assert update_helper.recover_pending(config) is False
        assert install_status(config.home)["install_phase"] == "recovery_required"
    assert journal.target.read_bytes() == old


def test_repeated_pre_worker_crashes_have_persistent_start_limit(install_fixture, monkeypatch):
    config, journal, old, _ = install_fixture
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper.sys, "executable", str(journal.target))
    journal.mark("replacing", helper={"path": "injected", "sha256": "injected"})
    calls = []
    def wait(timeout):
        assert 0 < timeout <= 1
        raise subprocess.TimeoutExpired("synthetic", timeout)
    monkeypatch.setattr(update_helper, "launch_helper", lambda *args: calls.append(True) or SimpleNamespace(wait=wait))
    for _ in range(8):
        update_helper.recover_pending(config)
    assert len(calls) == 3
    assert install_status(config.home)["install_phase"] == "recovery_required"
    assert journal.target.read_bytes() == old


@pytest.mark.parametrize("damage", ["missing", "invalid"])
def test_completed_cleanup_without_plan_does_not_invalidate_install(install_fixture, monkeypatch, damage):
    config, journal, old, new = install_fixture
    install_plan(config.home, journal.ticket, "previous-boot", executable=journal.target, frozen=True, journal=journal)
    journal.mark("completed")
    plan = journal.root / "install.json"
    if damage == "missing":
        plan.unlink()
    else:
        plan.write_text("{")
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    for _ in range(3):
        assert update_helper.recover_pending(config) is False
        state = json.loads(journal.path.read_bytes())
        assert state["phase"] == "completed" and state["cleanup_error"]
        status = install_status(config.home)
        assert status["install_phase"] == "completed"
        assert status["recovery_required"] and status["install_error"] == state["cleanup_error"]
    assert journal.target.read_bytes() == new
    assert journal.sibling("old").read_bytes() == old


@pytest.mark.parametrize("exc", [subprocess.CalledProcessError(1, "private"), subprocess.TimeoutExpired("private", 5)])
def test_prepare_failure_counted_before_copy(install_fixture, monkeypatch, caplog, exc):
    config, journal, old, _ = install_fixture
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper.sys, "executable", str(journal.target))
    journal.mark("prepared")
    def fail_copy(config):
        assert journal.refresh()["recovery_launch_attempts"] == 1
        raise exc
    monkeypatch.setattr(update_helper, "prepare_helper", fail_copy)
    for _ in range(3):
        assert not update_helper.recover_pending(config)
    assert journal.refresh()["phase"] == "recovery_required"
    assert journal.state["recovery_launch_attempts"] == 1
    assert type(exc).__name__ in caplog.text and "fail_copy:" in caplog.text
    assert "private" not in caplog.text and journal.target.read_bytes() == old


def test_short_lived_helper_does_not_close_desktop(install_fixture, monkeypatch):
    config, journal, old, _ = install_fixture
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper.sys, "executable", str(journal.target))
    journal.mark("prepared", helper={"path": "synthetic"})
    def wait(timeout):
        assert 0 < timeout <= 1
        return 1
    monkeypatch.setattr(update_helper, "launch_helper", lambda *args: SimpleNamespace(wait=wait))
    assert not update_helper.recover_pending(config)
    assert journal.refresh()["phase"] == "recovery_required"
    assert journal.target.read_bytes() == old


def test_surviving_worker_keeps_its_receipt(install_fixture, monkeypatch):
    config, journal, _, _ = install_fixture
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper.sys, "executable", str(journal.target))
    journal.mark("replacing", worker_ready=True, original_gui={"pid": 111})
    original = journal.path.read_bytes()
    worker = HomeLock(journal.root/"install-worker.lock")
    assert worker.acquire()
    try:
        assert update_helper.recover_pending(config)
        assert journal.path.read_bytes() == original
    finally:
        worker.close()


@pytest.mark.parametrize("malformed", ["root", "array", "phase", "deep"])
def test_bad_metadata_cannot_close_desktop(install_fixture, monkeypatch, malformed):
    config, journal, old, _ = install_fixture
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper.sys, "executable", str(journal.target))
    if malformed == "deep":
        journal.path.write_text("["*3000+"]"*3000)
    elif malformed == "phase":
        journal.path.write_text(json.dumps({"phase": []}))
    else:
        journal.mark("prepared", helper=[1] if malformed == "array" else {"path": str(journal.root)})
    for _ in range(2):
        assert not update_helper.recover_pending(config)
        assert install_status(config.home)["recovery_required"]
        assert journal.target.read_bytes() == old


@pytest.mark.parametrize("change", ["new_ticket", "worker", "advanced", "fast_exit"])
def test_late_launch_failure_does_not_replace_someone_elses_state(install_fixture, monkeypatch, change):
    config, journal, old, _ = install_fixture
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper.sys, "executable", str(journal.target))
    journal.mark("prepared", helper={"path": "synthetic"})
    worker = HomeLock(journal.root/"install-worker.lock")
    saved = []
    def launch(config, active, pid):
        if change == "new_ticket":
            journal.path.write_text(json.dumps({"ticket": str(uuid4()), "phase": "prepared"}))
        elif change == "worker":
            assert worker.acquire()
        else:
            journal.refresh()
            journal.mark("starting_service", worker_ready=True)
        saved.append(journal.path.read_bytes())
        if change == "fast_exit":
            return SimpleNamespace(wait=lambda timeout: 1)
        raise subprocess.CalledProcessError(1, "synthetic")
    monkeypatch.setattr(update_helper, "launch_helper", launch)
    try:
        result = update_helper.recover_pending(config)
        assert journal.path.read_bytes() == saved[0]
        assert journal.target.read_bytes() == old
        if change == "worker":
            assert result is True
    finally:
        worker.close()


def test_delayed_helper_rechecks_phase_after_lock(install_fixture, monkeypatch):
    import os
    config, journal, _, _ = install_fixture
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper, "helper_path", lambda _: Path(update_helper.sys.executable).resolve())
    journal.mark("prepared", original_gui={"pid": os.getpid()})
    acquire = HomeLock.acquire
    def completed(lock):
        journal.mark("rolled_back")
        return acquire(lock)
    monkeypatch.setattr(HomeLock, "acquire", completed)
    monkeypatch.setattr(update_helper, "launch_helper", lambda *a, **k: pytest.fail("Stale helper launched a worker"))
    assert update_helper.run_helper(config, journal.ticket, os.getpid()) == 0
    assert journal.refresh()["phase"] == "rolled_back"


def test_failed_handoff_cannot_reopen_completed_transaction(install_fixture, monkeypatch):
    from ccwa.app import desktop_update
    from ccwa.core.errors import AppError
    config, journal, _, _ = install_fixture
    monkeypatch.setattr(desktop_update, "NativeInstall", lambda *args: pytest.fail("Relaunch after rollback"))
    journal.mark("rolled_back")
    saved = journal.path.read_bytes()
    with pytest.raises(AppError) as error:
        desktop_update._rollback_handoff(SimpleNamespace(config=config), journal)
    assert error.value.code == "revision_conflict"
    assert journal.path.read_bytes() == saved


@pytest.mark.parametrize("failure", [
    subprocess.TimeoutExpired("whoami", 5, stderr=b"private-output"),
    subprocess.CalledProcessError(1, "whoami", stderr=b"private-output"),
])
def test_gui_permission_lookup_failure_does_not_begin_draining(install_fixture, monkeypatch, caplog, failure):
    from ccwa.app import desktop_update
    from ccwa.core.errors import AppError
    config, journal, _, _ = install_fixture
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    def fail_sid():
        raise failure
    monkeypatch.setattr(desktop_update, "current_user_sid", fail_sid)
    client = SimpleNamespace(post=lambda *a, **k: pytest.fail("Server would start draining"))
    session = SimpleNamespace(config=config, origin="http://127.0.0.1:12345",
        bootstrap=lambda url: {"ui_token": "synthetic"}, client=client)
    with pytest.raises(AppError) as error:
        desktop_update.apply(session, {"download_id": journal.plan["download_id"], "expected_runtime_revision": 0})
    assert error.value.code == "capability_unavailable"
    assert error.value.details["reason"] == "update_helper_start_failed"
    assert type(failure).__name__ in caplog.text and "fail_sid:" in caplog.text
    assert "whoami" not in caplog.text and "private-output" not in caplog.text
