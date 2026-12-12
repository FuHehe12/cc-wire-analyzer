# feature_ids: APP-01, NFR-02, NFR-07
"""Delete only terminal transaction artifacts whose identity still verifies."""
from ccwa.app.files import read_json, write_json, current_user_sid
from ccwa.app.update_install import _digest, _owned, _remove_stage, _verify_bundle
from ccwa.app.update_journal import InstallJournal, TERMINAL, install_locks
from ccwa.core.errors import AppError


def cleanup_backups(journal):
    """Health has already been acknowledged; cleanup failure cannot roll it back."""
    if journal.state["phase"] not in TERMINAL:
        return False
    try:
        expected = journal.state.get("new_sha256") if journal.state["phase"] == "completed" else journal.plan["target_sha256"]
        if _digest(journal.target) != expected:
            raise AppError("integrity_failed", details={"reason": "update_cleanup_changed"})
        for kind, digest in (("old", journal.plan["target_sha256"]), ("failed", journal.state.get("new_sha256"))):
            path = _owned(journal.sibling(kind))
            if path.exists():
                if digest is None or _digest(journal.binary(path)) != digest:
                    raise AppError("integrity_failed", details={"reason": "update_cleanup_changed"})
                _verify_bundle(journal, path)
                _remove_stage(path)
        journal.mark(journal.state["phase"], cleanup_error=None)
        return True
    except Exception as error:
        reason = error.details.get("reason", error.code) if isinstance(error, AppError) else "update_cleanup_pending"
        try:
            journal.mark(journal.state["phase"], cleanup_error=reason)
        except (OSError, AppError, ValueError):
            pass  # A later startup retries from the durable terminal journal.
        return False


def cleanup_terminal(home):
    """Called before a new plan and on startup, after both helper locks are free."""
    root = home/"updates"
    if not root.exists():
        return True
    with install_locks(root) as blocked:
        return False if blocked else cleanup_locked(home)


def cleanup_locked(home):
    """Caller holds both install locks through cleanup and any plan replacement."""
    state = read_json(home / "updates/install-state.json")
    if not state or state.get("archive"):
        return True
    if state.get("phase") not in TERMINAL:
        return False
    try:
        journal = InstallJournal(home, state["ticket"])
    except (AppError, OSError, ValueError, KeyError) as error:
        # Losing the plan prevents identity-safe cleanup, not an installation
        # whose new service and GUI already acknowledged health.
        reason = error.details.get("reason", error.code) if isinstance(error, AppError) else "update_cleanup_pending"
        try:
            if read_json(home / "updates/install-state.json") == state:
                write_json(home / "updates/install-state.json", state | {"cleanup_error": reason}, current_user_sid())
        except (OSError, AppError):
            pass  # Preserve the terminal state even when cleanup cannot record its error.
        return False
    try:
        journal.refresh()
        if not cleanup_backups(journal):
            return False
        if journal.state.get("helper") and not journal.state.get("helper_cleaned"):
            from ccwa.app.update_helper import helper_path
            from pathlib import Path
            path = Path(journal.state["helper"]["path"])
            # Missing after interrupted deletion is already clean. A present
            # replacement must verify its path, canonical UUID and old hash.
            if path.exists() or path.is_symlink():
                path = helper_path(journal)
                _remove_stage(path.parents[2] if journal.plan["platform"] == "darwin" else path)
            journal.mark(journal.state["phase"], helper_cleaned=True, cleanup_error=None)
        return True
    except Exception as error:
        reason = error.details.get("reason", error.code) if isinstance(error, AppError) else "update_cleanup_pending"
        try:
            journal.mark(journal.state["phase"], cleanup_error=reason)
        except (OSError, AppError, ValueError):
            pass  # A later startup retries from the durable terminal journal.
        return False
