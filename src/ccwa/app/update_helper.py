# feature_ids: APP-01, APP-02, NFR-02, NFR-07
"""Copied native supervisor survives both GUI exit and one failed installer worker."""
import os
import logging
from pathlib import Path
import shutil
import subprocess
import sys
import traceback
from uuid import uuid4

from ccwa.app.files import HomeLock, current_user_sid, private_file, read_json, write_json
from ccwa.app.update_journal import InstallJournal, TERMINAL, canonical, install_status
from ccwa.app.update_process import ProcessIdentity
from ccwa.app.updates import file_digest
from ccwa.core.errors import AppError


def prepare_helper(config):
    if not getattr(sys, "frozen", False):
        raise AppError("capability_unavailable", details={"reason": "installed_application_required"})
    source = Path(sys.executable).resolve()
    root = config.home/"updates"
    root.mkdir(parents=True, exist_ok=True)
    name = "helper-"+str(uuid4())
    created = None
    try:
        if sys.platform == "win32":
            helper = root/(name+".exe")
            with source.open("rb") as incoming, helper.open("xb") as outgoing:
                created = helper
                private_file(helper, current_user_sid())
                shutil.copyfileobj(incoming, outgoing, 1024*1024)
                outgoing.flush()
                os.fsync(outgoing.fileno())
        elif sys.platform == "darwin":
            bundle = source.parents[2]
            if bundle.suffix != ".app" or source.parent.name != "MacOS" or "/AppTranslocation/" in str(bundle):
                raise AppError("capability_unavailable", details={"reason": "application_bundle_required"})
            copied = root/(name+".app")
            copied.mkdir(mode=0o700)
            created = copied
            subprocess.run(["/usr/bin/ditto", str(bundle), str(copied)], check=True, capture_output=True, timeout=120)
            copied.chmod(0o700)
            helper = copied/source.relative_to(bundle)
        else:
            raise AppError("capability_unavailable")
        digest = file_digest(source)
        if file_digest(helper) != digest:
            raise AppError("integrity_failed", details={"reason": "update_helper_changed"})
        return {"path": str(helper), "sha256": digest}
    except BaseException:
        if created is not None:
            from ccwa.app.update_install import _remove_stage
            _remove_stage(created)
        raise



def helper_path(journal):
    data = journal.state.get("helper", {})
    if not isinstance(data, dict):
        raise AppError("integrity_failed", details={"reason": "update_helper_changed"})
    path = Path(data.get("path", ""))
    if not path.is_absolute() or path.is_symlink() or path.resolve() != path or not path.is_relative_to(journal.root) or path == journal.root:
        raise AppError("integrity_failed", details={"reason": "update_helper_changed"})
    relative = path.relative_to(journal.root)
    outer = relative.parts[0]
    suffix = ".app" if journal.plan["platform"] == "darwin" else ".exe"
    if not outer.startswith("helper-") or not outer.endswith(suffix):
        raise AppError("integrity_failed", details={"reason": "update_helper_changed"})
    canonical(outer[7:-len(suffix)])
    expected = (outer, "Contents", "MacOS", journal.target.name) if suffix == ".app" else (outer,)
    if relative.parts != expected or data.get("sha256") != journal.plan["target_sha256"] or file_digest(path) != data["sha256"]:
        raise AppError("integrity_failed", details={"reason": "update_helper_changed"})
    return path


def launch_helper(config, journal, gui_pid, *, worker=False):
    from ccwa.app.desktop_update import hidden_options
    command = [str(helper_path(journal)), "--ccwa-update-helper", journal.ticket, str(gui_pid)]
    if worker:
        command.append("--worker")
    return subprocess.Popen(command, **hidden_options(config))


def run_helper(config, ticket, gui_pid, *, worker=False):
    if not getattr(sys, "frozen", False):
        raise AppError("capability_unavailable", details={"reason": "installed_application_required"})
    journal = InstallJournal(config.home, ticket)
    lock = HomeLock(journal.root/("install-worker.lock" if worker else "install-supervisor.lock"))
    if not lock.acquire():
        return 0
    try:
        if journal.refresh()["phase"] in TERMINAL | {"recovery_required"}:
            return 0
        gui_record = journal.state.get("original_gui")
        if (not isinstance(gui_record, dict) or gui_record.get("pid") != gui_pid
                or Path(sys.executable).resolve() != helper_path(journal)):
            raise AppError("integrity_failed", details={"reason": "update_helper_identity_mismatch"})
        if worker:
            from ccwa.app.desktop_update import perform_install
            gui = ProcessIdentity(gui_pid)
            try:
                if gui.record() != journal.state["original_gui"]:
                    gui.marker = None  # The original GUI exited and its PID was reused.
                recovering = journal.state["phase"] not in {"prepared", "waiting_gui", "waiting_service"}
                perform_install(config, journal, gui, recovering=recovering)
            finally:
                gui.close()
            return 0
        # The supervisor runs from the retained helper copy. A hard worker exit
        # retries recovery; killing the supervisor alone leaves its worker alive.
        for _ in range(3):
            child = launch_helper(config, journal, gui_pid, worker=True)
            result = child.wait()
            state = journal.refresh()
            if state["phase"] in TERMINAL:
                return 0
            if result == 0:
                return 0  # Another worker owns the install lock.
        journal.mark("recovery_required", error="update_worker_interrupted")
        return 1
    finally:
        lock.close()


def _permitted_new_gui(journal):
    if os.environ.get("CCWA_V05_UPDATE_TICKET") != journal.ticket or journal.state["phase"] not in {"starting_gui", "restarting_old"}:
        return False
    expected = journal.plan["target_sha256"] if journal.state["phase"] == "restarting_old" else journal.state.get("new_sha256")
    return Path(sys.executable).resolve() == journal.target and file_digest(journal.target) == expected


def _log_failure(error):
    # Commands, exception messages and absolute paths may contain private data.
    frames = [f"{frame.f_code.co_name}:{line}" for frame, line in traceback.walk_tb(error.__traceback__)]
    logging.getLogger(__name__).error("Update recovery failed (%s) %s", type(error).__name__, " > ".join(frames))


RECOVERY_ERRORS = (AppError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def recover_pending(config):
    """A failed recovery launch must leave the installed desktop accessible."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        state = read_json(config.home/"updates"/"install-state.json")
        if not state or state.get("phase") == "recovery_required":
            return False
        if state.get("phase") in TERMINAL:
            from ccwa.app.update_cleanup import cleanup_terminal
            cleanup_terminal(config.home)
            return False
        try:
            journal = InstallJournal(config.home, state["ticket"])
        except RECOVERY_ERRORS as error:
            return _failed(config, state, error, "install_journal_invalid")
        try:
            return _recover_pending(config, journal)
        except RECOVERY_ERRORS as error:
            return _failed(config, journal.state, error, "update_helper_start_failed")
    except RECOVERY_ERRORS as error:
        _log_failure(error)
        return False


def _failed(config, expected, error, reason):
    """An old launcher must not label a successor's journal as failed."""
    if error is not None:
        _log_failure(error)
        if isinstance(error, AppError):
            reason = error.details.get("reason", error.code)
    root = config.home/"updates"
    gate = HomeLock(root/"install-supervisor.lock")
    worker = HomeLock(root/"install-worker.lock")
    try:
        if not gate.acquire() or not worker.acquire():
            return True
        path = root/"install-state.json"
        state = read_json(path)
        if state and state == expected and state.get("phase") not in TERMINAL | {"recovery_required"}:
            write_json(path, state | {"phase": "recovery_required", "error": reason}, current_user_sid())
        return False
    finally:
        worker.close()
        gate.close()


def _recover_pending(config, journal):
    """True hands this startup to a helper; caller exits instead of opening UI."""
    if _permitted_new_gui(journal):
        identity = ProcessIdentity(os.getpid())
        try:
            write_json(journal.root/("gui-started-"+journal.ticket+".json"),
                {"ticket": journal.ticket, "process": identity.record()}, journal.sid)
        finally:
            identity.close()
        return False
    gate = HomeLock(journal.root/"install-supervisor.lock")
    if not gate.acquire():
        return True
    worker = HomeLock(journal.root/"install-worker.lock")
    try:
        # The worker can survive a killed supervisor and still own the journal.
        if not worker.acquire():
            return True
        if journal.refresh()["phase"] in TERMINAL | {"recovery_required"}:
            return False
        if Path(sys.executable).resolve() != journal.target:
            journal.mark("recovery_required", error="install_target_changed")
            return False
        attempts = journal.state.get("recovery_launch_attempts", 0)
        if type(attempts) is not int or not 0 <= attempts < 3:
            journal.mark("recovery_required", error="update_helper_start_failed")
            return False
        journal.mark(journal.state["phase"], recovery_launch_attempts=attempts+1)
        helper = journal.state.get("helper") or prepare_helper(config)
        witness = ProcessIdentity(os.getpid())
        try:
            journal.mark(journal.state["phase"], helper=helper, original_gui=witness.record(), worker_ready=False)
        finally:
            witness.close()
    finally:
        worker.close()
        gate.close()
    child = launch_helper(config, journal, os.getpid())
    try:
        child.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        return True
    return _failed(config, journal.state, None, "update_helper_start_failed")


def mark_desktop_ready(config):
    """Called only after the trusted native page loaded, not when Popen returns."""
    ticket = os.environ.get("CCWA_V05_UPDATE_TICKET")
    if not ticket or install_status(config.home)["install_phase"] == "recovery_required":
        return
    journal = InstallJournal(config.home, ticket)
    if journal.state["phase"] in TERMINAL:
        return
    if not _permitted_new_gui(journal):
        raise AppError("integrity_failed", details={"reason": "update_gui_identity_mismatch"})
    identity = ProcessIdentity(os.getpid())
    try:
        write_json(journal.root/("gui-ready-"+ticket+".json"),
            {"ticket": ticket, "process": identity.record()}, journal.sid)
    finally:
        identity.close()
