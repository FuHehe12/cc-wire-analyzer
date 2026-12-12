# feature_ids: APP-01, NFR-02, NFR-07
"""Private install intent and bounded phase history, durable before each rename."""
from datetime import datetime, timezone
from pathlib import Path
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


def install_status(home):
    try:
        value = read_json(home/"updates"/"install-state.json")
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


def acknowledge_recovery(home, expected_error, sid):
    root = home/"updates"
    gate = HomeLock(root/"install-supervisor.lock")
    if not gate.acquire():
        raise AppError("busy", details={"reason": "update_helper_start_pending"})
    worker = HomeLock(root/"install-worker.lock")
    try:
        if not worker.acquire():
            raise AppError("busy", details={"reason": "update_worker_active"})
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
    finally:
        worker.close()
        gate.close()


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
        self.state = read_json(self.path)
        if self.state and (self.state.get("ticket") != self.ticket or self.state.get("phase") not in PHASES):
            raise AppError("revision_conflict", details={"reason": "install_journal_changed"})
        if not self.state:
            self.state = {"format": 1, "ticket": self.ticket, "phase": "prepared", "error": None, "history": []}

    def mark(self, phase, *, error=None, **values):
        if phase not in PHASES:
            raise ValueError("Invalid install phase")
        self.state.update(values)
        self.state["phase"] = phase
        if error is not None:
            self.state["error"] = error
        self.state["history"] = [*self.state.get("history", []),
            {"phase": phase, "at": datetime.now(timezone.utc).isoformat()}][-48:]
        write_json(self.path, self.state, self.sid)

    def refresh(self):
        state = read_json(self.path)
        if not state or state.get("ticket") != self.ticket or state.get("phase") not in PHASES:
            raise AppError("integrity_failed", details={"reason": "install_journal_changed"})
        self.state = state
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
