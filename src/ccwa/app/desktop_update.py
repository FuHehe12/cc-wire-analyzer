# feature_ids: APP-01, APP-02, NFR-02, NFR-07
"""Native update handoff; replacing a loaded GUI is exclusively helper work."""
import os
import subprocess
import sys
import time
from uuid import UUID, uuid4

from ccwa.app.desktop_launcher import service_command, service_environment, discover_current
from ccwa.app.files import HomeLock, current_user_sid, read_json
from ccwa.app.update_install import install_plan, recover_files
from ccwa.app.update_journal import InstallJournal, install_locks
from ccwa.app.update_process import ProcessIdentity, stop_record, descendant
from ccwa.core.errors import AppError, bad_parameter


def clean_environment(config):
    env = {key: value for key, value in os.environ.items() if not key.startswith("_PYI_")
        and key not in {"_MEIPASS2", "CCWA_V05_UPDATE_TICKET"}}
    env = service_environment(config, env)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def hidden_options(config):
    options = {"env": clean_environment(config), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL, "shell": False, "close_fds": True}
    if sys.platform == "win32":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    return options


def ready_service(config, process, version, old_boot, *, timeout=25, on_runtime=lambda current: None):
    import httpx
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        current = discover_current(config)
        if current and current["boot_id"] != old_boot:
            if not descendant(current["pid"], process.pid):
                raise AppError("integrity_failed", details={"reason": "updated_service_identity_mismatch"})
            on_runtime(current)
            if current["version"] != version:
                raise AppError("integrity_failed", details={"reason": "updated_version_mismatch"})
            with httpx.Client(trust_env=False, timeout=3, follow_redirects=False) as client:
                for path in ("/v05/", "/static/v05/app.mjs", "/static/v05/services/contracts.mjs", "/api/ai-guide?format=json"):
                    if client.get(f"http://127.0.0.1:{current['port']}"+path).status_code != 200:
                        raise AppError("integrity_failed", details={"reason": "updated_resource_missing"})
            return current
        if process.poll() not in (None, 0):
            raise AppError("capability_unavailable", details={"reason": "updated_service_failed"})
        time.sleep(.1)
    raise AppError("capability_unavailable", details={"reason": "updated_service_timeout"})


def acquire_service(config, *, timeout=20):
    lock = HomeLock(config.home/"service.lock")
    deadline = time.monotonic()+timeout
    while not lock.acquire():
        if time.monotonic() >= deadline:
            raise AppError("busy", details={"reason": "service_shutdown_timeout"})
        time.sleep(.1)
    return lock


class NativeInstall:
    """Injectable process/health boundary; transactions use the real filesystem."""
    def __init__(self, config, journal):
        self.config, self.journal = config, journal

    def record_process(self, label, process):
        identity = ProcessIdentity(process.pid)
        try:
            self.journal.mark(self.journal.state["phase"], **{label: identity.record()})
        finally:
            identity.close()

    def start_service(self, version, *, restoring=False):
        current = discover_current(self.config)
        if restoring and current and current["version"] == version:
            return current
        if restoring:
            lock = acquire_service(self.config)
            lock.close()
        command = service_command(self.config)
        command[0] = str(self.journal.target)
        process = subprocess.Popen(command, **hidden_options(self.config))
        self.record_process("service_process", process)
        current = ready_service(self.config, process, version, None if restoring else self.journal.plan["boot_id"],
            on_runtime=lambda data: self.record_process("runtime_process", type("Runtime", (), {"pid": data["pid"]})()))
        return current

    def start_gui(self):
        options = hidden_options(self.config)
        options["env"]["CCWA_V05_UPDATE_TICKET"] = self.journal.ticket
        if self.journal.plan["platform"] == "darwin":
            command = ["/usr/bin/open", "-n", str(self.journal.current)]
            for key, value in options["env"].items():
                if key.startswith("CCWA_V05_"):
                    command.extend(["--env", key+"="+value])
        else:
            command = [str(self.journal.target)]
        marker = self.journal.root/("gui-ready-"+self.journal.ticket+".json")
        marker.unlink(missing_ok=True)
        started = self.journal.root/("gui-started-"+self.journal.ticket+".json")
        started.unlink(missing_ok=True)
        process = subprocess.Popen(command, **options)
        # macOS open is a launcher. Only an actual loaded window supplies the
        # application identity in its private readiness marker.
        if self.journal.plan["platform"] != "darwin":
            self.record_process("gui_process", process)
        deadline = time.monotonic()+30
        while time.monotonic() < deadline:
            launched = read_json(started)
            if launched and launched.get("ticket") == self.journal.ticket and self.journal.state.get("gui_process") != launched["process"]:
                self.journal.mark(self.journal.state["phase"], gui_process=launched["process"])
            ready = read_json(marker)
            if ready and ready.get("ticket") == self.journal.ticket:
                identity = ProcessIdentity(ready["process"]["pid"])
                try:
                    if identity.record() == ready["process"] and not identity.exited():
                        self.journal.mark(self.journal.state["phase"], gui_process=ready["process"])
                        return
                finally:
                    identity.close()
            if process.poll() not in (None, 0):
                raise AppError("capability_unavailable", details={"reason": "updated_gui_failed"})
            time.sleep(.1)
        raise AppError("capability_unavailable", details={"reason": "updated_gui_timeout"})

    def stop_owned(self):
        # A worker may exit after the new UI wrote its startup marker but before
        # it observed it. Reading it here closes that restart/recovery window.
        started = read_json(self.journal.root/("gui-started-"+self.journal.ticket+".json"))
        if started and started.get("ticket") == self.journal.ticket:
            stop_record(started.get("process"))
        for label in ("gui_process", "runtime_process", "service_process"):
            stop_record(self.journal.state.get(label))

    def service_lock(self):
        return acquire_service(self.config)


def failure_context(error, phase):
    """Keep code location and native error numbers, never arbitrary error text."""
    trace = error.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    return {"phase": phase, "exception": type(error).__name__,
        "function": trace.tb_frame.f_code.co_name if trace else None,
        "line": trace.tb_lineno if trace else None,
        "errno": getattr(error, "errno", None), "winerror": getattr(error, "winerror", None)}


def perform_install(config, journal, gui, *, native=None, recovering=False, gui_timeout=30):
    """Restore bytes and restart old service/UI after a failed install or worker."""
    native = native or NativeInstall(config, journal)
    lock = None
    try:
        if recovering:
            journal.mark(journal.state["phase"], worker_ready=True)
            deadline = time.monotonic()+gui_timeout
            while not gui.exited():
                if time.monotonic() >= deadline:
                    raise AppError("busy", details={"reason": "gui_shutdown_timeout"})
                time.sleep(.1)
        if not recovering:
            journal.mark("waiting_gui", worker_ready=True)
            deadline = time.monotonic()+gui_timeout
            while not gui.exited():
                if time.monotonic() >= deadline:
                    raise AppError("busy", details={"reason": "gui_shutdown_timeout"})
                time.sleep(.1)
            journal.mark("waiting_service")
            lock = native.service_lock()
            install_plan(config.home, journal.ticket, journal.plan["boot_id"],
                executable=journal.target, platform=journal.plan["platform"], frozen=True, journal=journal)
            lock.close()
            lock = None
            journal.mark("starting_service")
            native.start_service(journal.plan["version"])
            journal.mark("starting_gui")
            native.start_gui()
            journal.mark("completed")
            from ccwa.app.update_cleanup import cleanup_backups
            cleanup_backups(journal)
            return
    except Exception as error:
        reason = error.details.get("reason", error.code) if isinstance(error, AppError) else "update_install_failed"
        journal.mark(journal.state["phase"], error=reason, failure_context=failure_context(error, journal.state["phase"]))
    finally:
        if lock:
            lock.close()
    try:
        native.stop_owned()
        if journal.sibling("old").exists():
            if not gui.exited():
                raise AppError("busy", details={"reason": "gui_shutdown_timeout"})
            lock = native.service_lock()
            try:
                recover_files(journal)
            finally:
                lock.close()
        else:
            from ccwa.app.updates import file_digest
            if file_digest(journal.target) != journal.plan["target_sha256"]:
                raise AppError("integrity_failed", details={"reason": "update_backup_invalid"})
            journal.mark("restarting_old")
        native.start_service(journal.plan["previous_version"], restoring=True)
        if gui.exited():
            native.start_gui()
        journal.mark("rolled_back")
    except Exception as error:
        reason = error.details.get("reason", error.code) if isinstance(error, AppError) else "update_recovery_failed"
        journal.mark("recovery_required", error=reason, recovery_failure_context=failure_context(error, journal.state["phase"]))
        raise


def apply(session, args):
    if not isinstance(args, dict) or set(args) != {"download_id", "expected_runtime_revision"} or type(args["expected_runtime_revision"]) is not int:
        raise bad_parameter("update", "invalid_install_request")
    UUID(args["download_id"])
    if not getattr(sys, "frozen", False):
        raise AppError("capability_unavailable", details={"reason": "installed_application_required"})
    from ccwa.app.update_helper import _log_failure, prepare_helper, launch_helper
    # Resolve permissions before the service accepts a draining request.
    try:
        sid = current_user_sid()
    except (OSError, AppError, subprocess.SubprocessError) as error:
        _log_failure(error)
        raise AppError("capability_unavailable", details={"reason": "update_helper_start_failed"}) from None
    token = session.bootstrap(session.origin+"/v05/?desktop=1")["ui_token"]
    response = session.client.post(session.origin+"/api/ui/update/prepare", json=args,
        headers={"X-CCWA-UI-Token": token, "Idempotency-Key": str(uuid4())})
    reply = response.json()
    if response.status_code != 200:
        error = reply.get("error", {})
        raise AppError(error.get("code", "busy"), details=error.get("details", {}))
    journal = InstallJournal(session.config.home, reply["data"]["ticket"], sid=sid)
    try:
        with install_locks(journal.root) as blocked:
            if blocked:
                raise AppError("busy", details={"reason": blocked})
            if journal.refresh()["phase"] != "prepared":
                raise AppError("revision_conflict", details={"reason": "install_journal_changed"})
            witness = ProcessIdentity(os.getpid())
            try:
                journal.mark("prepared", original_gui=witness.record())
            finally:
                witness.close()
            helper = prepare_helper(session.config)
            journal.mark("prepared", helper=helper)
        process = launch_helper(session.config, journal, os.getpid())
        deadline = time.monotonic()+20
        while time.monotonic() < deadline:
            state = journal.refresh()
            if state.get("worker_ready"):
                return {"scheduled": True, "updated": False, "version": journal.plan["version"]}
            if process.poll() is not None:
                break
            time.sleep(.1)
    except (OSError, AppError, subprocess.SubprocessError) as error:
        _log_failure(error)
    # A launch failure happened after the service accepted draining. Restore the
    # old service and a fresh leased UI without touching any executable bytes.
    with install_locks(journal.root) as blocked:
        if blocked:
            raise AppError("busy", details={"reason": blocked})
        return _rollback_handoff(session, journal)


def _rollback_handoff(session, journal):
    if journal.refresh()["phase"] != "prepared":
        raise AppError("revision_conflict", details={"reason": "install_journal_changed"})
    try:
        journal.mark("restarting_old", error="update_helper_start_failed")
        native = NativeInstall(session.config, journal)
        native.start_service(journal.plan["previous_version"], restoring=True)
        native.start_gui()
        journal.mark("rolled_back")
        return {"scheduled": True, "updated": False, "rolled_back": True, "version": journal.plan["previous_version"]}
    except Exception as error:
        from ccwa.app.update_helper import _log_failure
        _log_failure(error)
        try:
            journal.mark("recovery_required", error="update_helper_start_failed")
        except (OSError, AppError, subprocess.SubprocessError) as persistence_error:
            _log_failure(persistence_error)
        raise AppError("capability_unavailable", details={"reason": "update_helper_start_failed"}) from None


def run_helper(config, ticket, gui_pid, *, worker=False):
    from ccwa.app.update_helper import run_helper as run
    return run(config, ticket, gui_pid, worker=worker)


def recover_pending(config):
    from ccwa.app.update_helper import recover_pending as recover
    return recover(config)


def mark_desktop_ready(config):
    from ccwa.app.update_helper import mark_desktop_ready as mark
    return mark(config)
