"""Install invariants use synthetic bytes; process launch/health is injected."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ccwa.app import update_journal, desktop_update, update_helper
from ccwa.app.files import HomeLock
from ccwa.app.update_install import install_plan, recover_files
from ccwa.app.update_journal import InstallJournal, install_status
from ccwa.core.errors import AppError


@pytest.mark.parametrize("failure_at", [1, 2])
def test_production_replace_failure_preserves_old_and_removes_stage(install_fixture, monkeypatch, failure_at):
    import os
    config, journal, old, _ = install_fixture
    real_replace = os.replace
    calls = 0
    def replace(source, target):
        nonlocal calls
        calls += 1
        if calls == failure_at:
            raise PermissionError("synthetic sharing violation")
        return real_replace(source, target)
    monkeypatch.setattr("ccwa.app.update_install.os.replace", replace)
    with pytest.raises(PermissionError):
        install_plan(config.home, journal.ticket, "previous-boot", executable=journal.target, frozen=True, journal=journal)
    assert journal.target.read_bytes() == old
    assert not journal.sibling("new").exists()


def test_macos_failed_stage_is_cleaned_and_failed_bundle_is_not_launchable(install_fixture, tmp_path, monkeypatch):
    import shutil
    from ccwa.app.update_install import _stage
    _, journal, old, _ = install_fixture
    bundle = tmp_path / "Application.app"
    target = bundle / "Contents/MacOS/application"
    target.parent.mkdir(parents=True); target.write_bytes(old)
    journal.target = target
    journal.plan.update(platform="darwin", target=str(target))
    def run(command, **kwargs):
        if command[0] == "/usr/bin/codesign":
            if Path(command[-1]) == journal.sibling("new"):
                raise OSError("synthetic final staged signature failure")
        elif command[0] == "/usr/bin/ditto" and "-x" in command:
            extracted = Path(command[-1]) / "Incoming.app/Contents/MacOS/application"
            extracted.parent.mkdir(parents=True); extracted.write_bytes(b"new")
        elif command[0] == "/usr/bin/ditto":
            shutil.copytree(command[1], command[2])
        else:
            raise AssertionError(command)
    monkeypatch.setattr("ccwa.app.update_install.subprocess.run", run)
    with pytest.raises(OSError):
        _stage(journal, journal.root / "unused-fixture-archive")
    assert not journal.sibling("new").exists()
    assert not (journal.root / ("unpack-" + journal.ticket)).exists()
    assert journal.target.read_bytes() == old
    assert journal.sibling("failed").suffix != ".app"


def test_recovery_before_rename_removes_abandoned_stage(install_fixture):
    _, journal, old, new = install_fixture
    journal.sibling("new").write_bytes(new)
    journal.mark("staging")
    recover_files(journal)
    assert journal.target.read_bytes() == old
    assert not journal.sibling("new").exists()


@pytest.fixture
def install_fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(update_journal, "write_json", lambda path, data, sid: path.write_text(json.dumps(data)))
    monkeypatch.setattr(update_journal, "write_bytes", lambda path, data, sid: path.write_bytes(data))
    root = tmp_path/"home"/"updates"
    root.mkdir(parents=True)
    target = tmp_path/"application.exe"
    target.write_bytes(b"old installed synthetic executable")
    source = root/(str(uuid4())+".verified")
    source.write_bytes(b"new verified synthetic executable")
    plan = {"ticket": str(uuid4()), "boot_id": "previous-boot", "download_id": source.stem,
        "target": str(target), "platform": "win32", "version": "9.1.0", "previous_version": "9.0.0",
        "target_sha256": hashlib.sha256(target.read_bytes()).hexdigest(), "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
    (root/"install.json").write_text(json.dumps(plan))
    journal = InstallJournal(root.parent, plan["ticket"], sid="synthetic")
    journal.mark("prepared")
    return SimpleNamespace(home=root.parent), journal, target.read_bytes(), source.read_bytes()


class Gui:
    def __init__(self, gone=True):
        self.gone = gone

    def exited(self):
        return self.gone


class Native:
    def __init__(self, config, journal, *, failure=None):
        self.config, self.journal, self.failure = config, journal, failure
        self.events = []
        self.guis = 0
        self.locks = 0

    def service_lock(self):
        self.locks += 1
        if self.failure == "shutdown" and self.locks == 1:
            raise AppError("busy", details={"reason": "service_shutdown_timeout"})
        lock = HomeLock(self.config.home/"service.lock")
        assert lock.acquire()
        return lock

    def start_service(self, version, *, restoring=False):
        self.events.append(("service", version, restoring))
        if self.failure == "new_service" and not restoring:
            raise AppError("capability_unavailable", details={"reason": "updated_service_failed"})

    def start_gui(self):
        self.guis += 1
        self.events.append(("gui", self.guis))
        if self.failure in {"new_gui", "stop"} and self.guis == 1:
            raise AppError("capability_unavailable", details={"reason": "updated_gui_failed"})

    def stop_owned(self):
        self.events.append(("stop",))
        if self.failure == "stop":
            raise AppError("busy", details={"reason": "update_process_stop_failed"})


@pytest.mark.parametrize("failure", [None, "new_service", "new_gui", "shutdown"])
def test_transaction_verifies_ui_or_automatically_restarts_old(install_fixture, failure):
    config, journal, old, new = install_fixture
    native = Native(config, journal, failure=failure)
    desktop_update.perform_install(config, journal, Gui(), native=native)
    assert journal.target.read_bytes() == (new if failure is None else old)
    assert journal.state["phase"] == ("completed" if failure is None else "rolled_back")
    if failure:
        assert ("service", "9.0.0", True) in native.events
        assert native.events[-1][0] == "gui"
        assert journal.state["error"]
    else:
        assert native.events == [("service", "9.1.0", False), ("gui", 1)]
        assert not journal.sibling("old").exists()
    assert not install_status(config.home)["recovery_required"]


def test_live_original_gui_prevents_every_replacement(install_fixture):
    config, journal, old, _ = install_fixture
    native = Native(config, journal)
    desktop_update.perform_install(config, journal, Gui(False), native=native, gui_timeout=0)
    assert journal.target.read_bytes() == old
    assert not journal.sibling("old").exists()
    assert native.locks == 0 and native.guis == 0
    assert journal.state["error"] == "gui_shutdown_timeout"


def test_unexpected_install_error_keeps_safe_diagnostic_without_exception_text(install_fixture):
    config, journal, old, _ = install_fixture
    native = Native(config, journal)
    def start_gui():
        native.guis += 1
        if native.guis == 1:
            raise KeyError("secret must never enter the diagnostic")
    native.start_gui = start_gui
    desktop_update.perform_install(config, journal, Gui(), native=native)
    assert journal.target.read_bytes() == old
    assert journal.state["failure_context"]["exception"] == "KeyError"
    assert journal.state["failure_context"]["phase"] == "starting_gui"
    assert "secret must never" not in str(journal.state)


def test_failed_stop_keeps_backup_and_new_file_until_safe_retry(install_fixture):
    config, journal, old, new = install_fixture
    with pytest.raises(AppError) as failure:
        desktop_update.perform_install(config, journal, Gui(), native=Native(config, journal, failure="stop"))
    assert failure.value.details["reason"] == "update_process_stop_failed"
    assert journal.state["phase"] == "recovery_required"
    assert journal.target.read_bytes() == new and journal.sibling("old").read_bytes() == old
    desktop_update.perform_install(config, journal, Gui(), native=Native(config, journal), recovering=True)
    assert journal.target.read_bytes() == old and journal.state["phase"] == "rolled_back"


def test_recovery_rejects_unknown_current_bytes_without_overwriting(install_fixture):
    config, journal, old, _ = install_fixture
    install_plan(config.home, journal.ticket, "previous-boot", executable=journal.target, frozen=True, journal=journal)
    journal.target.write_bytes(b"unrelated local change")
    with pytest.raises(AppError):
        recover_files(journal)
    assert journal.target.read_bytes() == b"unrelated local change"
    assert journal.sibling("old").read_bytes() == old
    assert journal.state["phase"] == "recovery_required"


def test_no_bare_pid_or_outside_helper_path(install_fixture):
    _, journal, _, _ = install_fixture
    journal.mark("prepared", helper={"path": str(journal.target), "sha256": journal.plan["target_sha256"]})
    with pytest.raises(AppError) as error:
        update_helper.helper_path(journal)
    assert error.value.details["reason"] == "update_helper_changed"


def test_supervisor_retries_after_nonzero_worker_and_accepts_only_terminal(install_fixture, monkeypatch):
    config, journal, _, _ = install_fixture
    import os
    import sys
    journal.mark("prepared", original_gui={"pid": os.getpid(), "created": "synthetic"})
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper, "helper_path", lambda journal: Path(sys.executable).resolve())
    calls = []
    class Child:
        def wait(self):
            if len(calls) == 1:
                journal.mark("saving_old")
                return 77
            journal.mark("rolled_back", error="update_worker_interrupted")
            return 0
    def launch(config, journal, pid, worker=False):
        assert worker
        calls.append(pid)
        return Child()
    monkeypatch.setattr(update_helper, "launch_helper", launch)
    assert update_helper.run_helper(config, journal.ticket, os.getpid()) == 0
    assert len(calls) == 2 and journal.refresh()["phase"] == "rolled_back"


def test_clean_child_environment_removes_bootloader_state(monkeypatch, tmp_path):
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", "old extraction")
    monkeypatch.setenv("_MEIPASS2", "old extraction")
    monkeypatch.setenv("CCWA_V05_UPDATE_TICKET", "stale")
    config = SimpleNamespace(home=tmp_path, discovery_home=tmp_path/"discovery", claude_settings=None,
        opencode_config=None, dsh_config=None)
    env = desktop_update.clean_environment(config)
    assert not any(key.startswith("_PYI_") for key in env)
    assert "_MEIPASS2" not in env and "CCWA_V05_UPDATE_TICKET" not in env
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


@pytest.mark.parametrize("helper_fails", [False, True])
def test_gui_bridge_reports_handoff_and_recovers_failed_helper_launch(install_fixture, monkeypatch, helper_fails):
    config, journal, old, _ = install_fixture
    import sys
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper, "prepare_helper", lambda config: {"path": "synthetic", "sha256": "synthetic"})
    def launch(config, journal, pid):
        if helper_fails:
            raise OSError("synthetic executable blocked")
        journal.mark("waiting_gui", worker_ready=True)
        return SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(update_helper, "launch_helper", launch)
    native = Native(config, journal)
    monkeypatch.setattr(desktop_update, "NativeInstall", lambda config, journal: native)
    response = SimpleNamespace(status_code=200, json=lambda: {"data": {"ticket": journal.ticket}})
    session = SimpleNamespace(config=config, origin="http://127.0.0.1:12345",
        bootstrap=lambda url: {"ui_token": "synthetic"}, client=SimpleNamespace(post=lambda *args, **kwargs: response))
    result = desktop_update.apply(session, {"download_id": journal.plan["download_id"], "expected_runtime_revision": 0})
    assert result["scheduled"] and result["updated"] is False
    assert journal.target.read_bytes() == old
    if helper_fails:
        assert result["rolled_back"]
        assert native.events == [("service", "9.0.0", True), ("gui", 1)]


def test_new_gui_startup_and_loaded_are_distinct_private_receipts(install_fixture, monkeypatch):
    config, journal, _, _ = install_fixture
    import sys
    install_plan(config.home, journal.ticket, "previous-boot", executable=journal.target, frozen=True, journal=journal)
    journal.mark("starting_gui")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(journal.target))
    monkeypatch.setenv("CCWA_V05_UPDATE_TICKET", journal.ticket)
    assert update_helper.recover_pending(config) is False
    assert (journal.root/("gui-started-"+journal.ticket+".json")).is_file()
    ready = journal.root/("gui-ready-"+journal.ticket+".json")
    assert not ready.exists()
    update_helper.mark_desktop_ready(config)
    receipt = json.loads(ready.read_text())
    assert receipt["ticket"] == journal.ticket and receipt["process"]["created"]
    journal.mark("completed")
    update_helper.mark_desktop_ready(config)  # A subsequent webview reload is harmless.


@pytest.mark.parametrize("damage", ["recovery_required", "missing_plan", "invalid_journal"])
def test_unrecoverable_update_allows_repeated_desktop_startup(install_fixture, monkeypatch, damage):
    config, journal, _, _ = install_fixture
    import sys
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(journal.target))
    monkeypatch.setattr(update_helper, "launch_helper", lambda *a, **k: pytest.fail("No endless helper restart"))
    if damage == "recovery_required":
        journal.mark("recovery_required", error="update_backup_invalid")
    elif damage == "missing_plan":
        (journal.root/"install.json").unlink()
    else:
        journal.path.write_text("{")
    for _ in range(3):
        assert update_helper.recover_pending(config) is False
        state = install_status(config.home)
        assert state["recovery_required"] and state["install_error"]


def test_rejected_prepare_does_not_copy_helper(install_fixture, monkeypatch):
    config, journal, _, _ = install_fixture
    import sys
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper, "prepare_helper", lambda *a: pytest.fail("Prepare was not accepted"))
    response = SimpleNamespace(status_code=409, json=lambda: {"error": {"code": "revision_conflict"}})
    session = SimpleNamespace(config=config, origin="http://127.0.0.1:12345", bootstrap=lambda url: {"ui_token": "synthetic"},
        client=SimpleNamespace(post=lambda *args, **kwargs: response))
    with pytest.raises(AppError) as error:
        desktop_update.apply(session, {"download_id": journal.plan["download_id"], "expected_runtime_revision": 0})
    assert error.value.code == "revision_conflict"


def test_acknowledging_failed_update_preserves_files_and_journal(install_fixture):
    from ccwa.app.update_journal import acknowledge_recovery
    config, journal, old, new = install_fixture
    with pytest.raises(AppError):
        acknowledge_recovery(config.home, "update_backup_invalid", journal.sid)
    journal.mark("recovery_required", error="update_backup_invalid")
    with pytest.raises(AppError):
        acknowledge_recovery(config.home, "outdated_reason", journal.sid)
    acknowledge_recovery(config.home, "update_backup_invalid", journal.sid)
    assert not install_status(config.home)["recovery_required"]
    assert journal.target.read_bytes() == old
    assert (journal.root/(journal.plan["download_id"]+".verified")).read_bytes() == new
    assert list(journal.root.glob("recovery-*/install-state.json"))


def test_packaged_entry_dispatches_private_helper_before_desktop(monkeypatch):
    from ccwa import entry
    from ccwa.app import config as configuration
    calls = []
    config = SimpleNamespace()
    monkeypatch.setattr(configuration, "load_config", lambda *args, **kwargs: config)
    monkeypatch.setattr(desktop_update, "run_helper", lambda cfg, ticket, pid, worker=False:
        calls.append((cfg, ticket, pid, worker)) or 7)
    ticket = str(uuid4())
    assert entry.main(["--ccwa-update-helper", ticket, "123", "--worker"]) == 7
    assert calls == [(config, ticket, 123, True)]
    assert entry.main(["--worker"]) != 0
    assert entry.main(["--ccwa-update-helper", ticket, "0"]) != 0
    assert len(calls) == 1


def test_desktop_startup_hands_recovery_to_helper_before_attaching(monkeypatch):
    from ccwa.app import desktop
    config = SimpleNamespace()
    monkeypatch.setattr(desktop_update, "recover_pending", lambda value: value is config)
    monkeypatch.setattr(desktop, "attach_or_start", lambda *args: pytest.fail("Recovery must precede service attachment"))
    assert desktop.run_desktop(config) == 0


def test_only_trusted_loaded_native_page_marks_update_ready(monkeypatch):
    from ccwa.app.desktop import DesktopBridge
    events = []
    config = SimpleNamespace()
    session = SimpleNamespace(config=config, trusted=lambda url: url == "local", close=lambda: events.append("closed"))
    bridge = DesktopBridge(session)
    bridge._window = SimpleNamespace(get_current_url=lambda: "local", destroy=lambda: events.append("destroyed"))
    monkeypatch.setattr(desktop_update, "mark_desktop_ready", lambda value: events.append(value))
    bridge._loaded()
    assert events == [config]
    bridge._window.get_current_url = lambda: "external"
    bridge._loaded()
    assert events == [config, "closed", "destroyed"]


def test_completed_startup_cleans_verified_helper_and_backup(install_fixture, monkeypatch):
    config, journal, old, new = install_fixture
    install_plan(config.home, journal.ticket, "previous-boot", executable=journal.target, frozen=True, journal=journal)
    helper = journal.root / ("helper-" + str(uuid4()) + ".exe")
    helper.write_bytes(old)
    journal.mark("completed", helper={"path": str(helper), "sha256": journal.plan["target_sha256"]})
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    assert update_helper.recover_pending(config) is False
    assert not helper.exists() and not journal.sibling("old").exists()
    assert journal.target.read_bytes() == new


def test_completed_cleanup_defers_locked_helper_and_preserves_changed_backup(install_fixture, monkeypatch):
    config, journal, old, _ = install_fixture
    helper = journal.root / ("helper-" + str(uuid4()) + ".exe")
    helper.write_bytes(old)
    journal.sibling("old").write_bytes(b"unrelated backup")
    journal.mark("completed", helper={"path": str(helper), "sha256": journal.plan["target_sha256"]})
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    gate = HomeLock(journal.root / "install-worker.lock")
    assert gate.acquire()
    try:
        assert update_helper.recover_pending(config) is False
        assert helper.exists()
    finally:
        gate.close()
    assert update_helper.recover_pending(config) is False
    assert journal.sibling("old").read_bytes() == b"unrelated backup"
    assert journal.refresh().get("cleanup_error") == "update_cleanup_changed"


def test_helper_copy_failure_removes_only_created_partial(install_fixture, monkeypatch):
    config, journal, _, _ = install_fixture
    monkeypatch.setattr(update_helper.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_helper.sys, "executable", str(journal.target))
    monkeypatch.setattr(update_helper, "private_file", lambda *args: None)
    def failed_copy(source, target, *args):
        target.write(b"partial")
        raise OSError("injected copy failure")
    monkeypatch.setattr(update_helper.shutil, "copyfileobj", failed_copy)
    with pytest.raises(OSError):
        update_helper.prepare_helper(config)
    assert list(journal.root.glob("helper-*")) == []


def test_cleanup_failure_does_not_rollback_healthy_new_version(install_fixture, monkeypatch):
    config, journal, old, new = install_fixture
    def locked(path):
        raise PermissionError("synthetic occupied old file")
    monkeypatch.setattr("ccwa.app.update_cleanup._remove_stage", locked)
    native = Native(config, journal)
    desktop_update.perform_install(config, journal, Gui(), native=native)
    assert journal.state["phase"] == "completed"
    assert journal.state["cleanup_error"] == "update_cleanup_pending"
    assert journal.target.read_bytes() == new and journal.sibling("old").read_bytes() == old
    assert ("stop",) not in native.events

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
    monkeypatch.setattr(update_helper, "launch_helper", lambda *args: calls.append(True) or SimpleNamespace(poll=lambda: None))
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
