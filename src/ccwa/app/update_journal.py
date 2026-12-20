# feature_ids: APP-01, NFR-02, NFR-07
"""Private install intent and bounded phase history, durable before each rename."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import errno
from pathlib import Path
import sys
from time import sleep
from uuid import UUID, uuid4

from ccwa.app.files import HomeLock, current_user_sid, read_json, write_json, write_bytes
from ccwa.core.errors import AppError


TERMINAL = frozenset({"completed", "rolled_back", "aborted"})
PHASES = frozenset({"prepared", "waiting_gui", "waiting_service", "staging", "staged",
    "saving_old", "old_saved", "replacing", "replaced", "starting_service", "starting_gui",
    "rolling_back", "restoring_old", "restarting_old", "recovery_required", *TERMINAL})


def canonical(value):
    try:
        result = str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise AppError("integrity_failed", details={"reason": "invalid_install_identity"}) from None
    if result != value:
        raise AppError("integrity_failed", details={"reason": "invalid_install_identity"})
    return result


def read_install_state(home):
    """Windows open() may briefly return EACCES during atomic replacement."""
    path = home / "updates/install-state.json"
    for attempt in range(3):
        try:
            return read_json(path)
        except PermissionError as error:
            if sys.platform != "win32" or error.errno != errno.EACCES or attempt == 2:
                raise
            sleep(.025)


def install_status(home):
    try:
        value = read_install_state(home)
        if not value:
            return {"install_phase": None, "install_error": None, "recovery_required": False}
        if not isinstance(value.get("phase"), str) or value["phase"] not in PHASES:
            raise ValueError("Invalid install phase")
        # Successful installation and unfinished cleanup are separate facts.
        # Keep the terminal phase, but expose the existing archive action when
        # the cleanup plan can no longer be verified.
        cleanup_error = value.get("cleanup_error") if value["phase"] in TERMINAL and not value.get("archive") else None
        return {"install_phase": value["phase"], "install_error": cleanup_error or value.get("error"),
            "recovery_required": value["phase"] not in TERMINAL or bool(cleanup_error)}
    except (OSError, ValueError):
        return {"install_phase": "recovery_required", "install_error": "install_journal_invalid", "recovery_required": True}


def install_lock(root, *, worker):
    return HomeLock(root/("install-worker.lock" if worker else "install-supervisor.lock"))


@contextmanager
def install_locks(root):
    """External writers take supervisor then worker. A worker may outlive its supervisor."""
    gate = install_lock(root, worker=False)
    worker = install_lock(root, worker=True)
    try:
        if not gate.acquire():
            yield "update_helper_start_pending"
        elif not worker.acquire():
            yield "update_worker_active"
        else:
            yield None
    finally:
        worker.close()
        gate.close()


def fail_pending(home, expected, reason, *, plan=None):
    """Return True if the running helper still owns this handoff."""
    root = home/"updates"
    with install_locks(root) as blocked:
        if blocked:
            return True
        path = root/"install-state.json"
        state = read_install_state(home)
        if (state and state == expected and state.get("phase") not in TERMINAL | {"recovery_required"}
                and (plan is None or read_json(root/"install.json") == plan)):
            write_json(path, state | {"phase": "recovery_required", "error": reason}, current_user_sid())
        return False


def begin_install(home, plan, sid):
    from ccwa.app.update_cleanup import cleanup_locked
    root = home/"updates"
    with install_locks(root) as blocked:
        if blocked:
            raise AppError("busy", details={"reason": blocked})
        if install_status(home)["recovery_required"]:
            raise AppError("busy", details={"reason": "installation_pending"})
        if not cleanup_locked(home):
            raise AppError("busy", details={"reason": "update_cleanup_pending"})
        ticket = canonical(plan["ticket"])
        write_json(root/"install.json", plan, sid)
        write_json(root/"install-state.json", {"format": 1, "ticket": ticket,
            "phase": "prepared", "error": None, "history": []}, sid)


def acknowledge_recovery(home, expected_error, sid):
    root = home/"updates"
    with install_locks(root) as blocked:
        if blocked:
            raise AppError("busy", details={"reason": blocked})
        state = install_status(home)
        archivable = state["install_phase"] == "recovery_required" or (
            state["install_phase"] in TERMINAL and state["recovery_required"])
        if not archivable or state["install_error"] != expected_error:
            raise AppError("revision_conflict", details={"reason": "install_journal_changed"})
        archive = root/("recovery-"+str(uuid4()))
        archive.mkdir()
        for name in ("install-state.json", "install.json"):
            path = root/name
            if path.is_file() and not path.is_symlink():
                write_bytes(archive/name, path.read_bytes(), sid)
        write_json(root/"install-state.json", {"format": 1, "ticket": str(uuid4()),
            "phase": "aborted", "error": expected_error, "history": [], "archive": archive.name}, sid)


class InstallJournal:
    def __init__(self, home, ticket, *, sid=None):
        self.home, self.root = Path(home), Path(home)/"updates"
        self.ticket = canonical(ticket)
        self.sid = current_user_sid() if sid is None else sid
        self.path = self.root/"install-state.json"
        self.plan = read_json(self.root/"install.json")
        if not self.plan or self.plan.get("ticket") != self.ticket:
            raise AppError("revision_conflict", details={"reason": "install_plan_changed"})
        canonical(self.plan.get("download_id"))
        self.target = Path(self.plan.get("target", ""))
        if not self.target.is_absolute() or self.target.is_symlink() or self.target.resolve() != self.target:
            raise AppError("integrity_failed", details={"reason": "install_target_changed"})
        self._plan = deepcopy(self.plan)
        self.state = read_install_state(self.home)
        self._saved = deepcopy(self.state)
        if self.state and (self.state.get("ticket") != self.ticket or self.state.get("phase") not in PHASES):
            raise AppError("revision_conflict", details={"reason": "install_journal_changed"})
        if not self.state:
            self.state = {"format": 1, "ticket": self.ticket, "phase": "prepared", "error": None, "history": []}

    def mark(self, phase, *, error=None, **values):
        if phase not in PHASES:
            raise ValueError("Invalid install phase")
        # Callers hold the worker lock (or both locks). A stale handle must
        # never publish over a newer ticket or another phase of this ticket.
        if read_install_state(self.home) != self._saved or read_json(self.root/"install.json") != self._plan:
            raise AppError("revision_conflict", details={"reason": "install_journal_changed"})
        state = self.state | values | {"phase": phase}
        if error is not None:
            state["error"] = error
        state["history"] = [*self.state.get("history", []),
            {"phase": phase, "at": datetime.now(timezone.utc).isoformat()}][-48:]
        write_json(self.path, state, self.sid)
        self.state, self._saved = state, deepcopy(state)

    def refresh(self):
        state = read_install_state(self.home)
        if (not state or state.get("ticket") != self.ticket or state.get("phase") not in PHASES
                or read_json(self.root/"install.json") != self._plan):
            raise AppError("integrity_failed", details={"reason": "install_journal_changed"})
        self.state, self._saved = state, deepcopy(state)
        return state

    @property
    def current(self):
        if self.plan["platform"] == "darwin":
            if self.target.parent.name != "MacOS" or self.target.parent.parent.name != "Contents" or self.target.parents[2].suffix != ".app":
                raise AppError("integrity_failed", details={"reason": "application_bundle_required"})
            return self.target.parents[2]
        return self.target

    def sibling(self, kind):
        if kind not in {"new", "old", "failed"}:
            raise ValueError("Invalid install sibling")
        current = self.current
        suffix = ".quarantined" if kind == "failed" and current.suffix == ".app" else ".app" if current.suffix == ".app" else ""
        return current.with_name(current.name+".ccwa-"+kind+"-"+self.ticket+suffix)

    def binary(self, path):
        return path/self.target.relative_to(self.current) if self.plan["platform"] == "darwin" else path
