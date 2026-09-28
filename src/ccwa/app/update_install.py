# feature_ids: APP-01, NFR-02, NFR-07
"""Native replacement transaction with retained backup and explicit rollback."""
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import UUID, uuid4

from ccwa.app.files import read_json
from ccwa.app.updates import file_digest
from ccwa.app.update_journal import InstallJournal
from ccwa.core.errors import AppError


@dataclass
class Replacement:
    current: Path
    backup: Path
    journal: InstallJournal | None = None

    def rollback(self):
        if self.journal is not None:
            return recover_files(self.journal)
        failed = self.current.with_name(self.current.name+".ccwa-failed-"+str(uuid4()))
        if self.current.exists():
            os.rename(self.current, failed)
        try:
            os.rename(self.backup, self.current)
        except BaseException:
            if failed.exists() and not self.current.exists():
                os.rename(failed, self.current)
            raise


def replace_file(source, current, expected, *, replace=os.replace):
    """Only source/current are caller-selected native paths; HTTP never supplies them."""
    source, current = Path(source), Path(current)
    if source.is_symlink() or current.is_symlink() or file_digest(source) != expected:
        raise AppError("integrity_failed", details={"reason": "update_file_changed"})
    identity = str(uuid4())
    staging = current.with_name(current.name+".ccwa-new-"+identity)
    backup = current.with_name(current.name+".ccwa-old-"+identity)
    try:
        with source.open("rb") as incoming, staging.open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing, 1024*1024)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        if file_digest(staging) != expected:
            raise AppError("integrity_failed")
        replace(current, backup)
        try:
            replace(staging, current)
        except BaseException:
            replace(backup, current)
            raise
        return Replacement(current, backup)
    finally:
        staging.unlink(missing_ok=True)


def replace_bundle(archive, executable):
    current = executable.parent.parent.parent
    if current.suffix != ".app" or executable.parent.name != "MacOS" or executable.parent.parent.name != "Contents":
        raise AppError("capability_unavailable", details={"reason": "application_bundle_required"})
    if "/AppTranslocation/" in str(current):
        raise AppError("capability_unavailable", details={"reason": "move_app_to_applications"})
    staging = current.with_name(".ccwa-update-"+str(uuid4()))
    staging.mkdir()
    try:
        subprocess.run(["/usr/bin/ditto", "-x", "-k", str(archive), str(staging)], check=True, capture_output=True, timeout=120)
        candidates = list(staging.glob("*.app"))
        if len(candidates) != 1 or not (candidates[0]/"Contents"/"MacOS"/executable.name).is_file():
            raise AppError("integrity_failed", details={"reason": "update_bundle_layout"})
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(candidates[0])], check=True, capture_output=True, timeout=60)
        backup = current.with_name(current.stem+".ccwa-old-"+str(uuid4())+".app")
        os.rename(current, backup)
        try:
            os.rename(candidates[0], current)
        except BaseException:
            os.rename(backup, current)
            raise
        return Replacement(current, backup)
    finally:
        shutil.rmtree(staging)


def _digest(path):
    return file_digest(path) if path.is_file() and not path.is_symlink() else None


def _owned(path):
    if path.is_symlink() or path.resolve() != path:
        raise AppError("integrity_failed", details={"reason": "install_sibling_changed"})
    return path


def _remove_stage(path):
    _owned(path)
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _verify_bundle(journal, path):
    if journal.plan["platform"] == "darwin":
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(path)],
            check=True, capture_output=True, timeout=60)


def recover_files(journal, *, fault=lambda phase: None):
    """Idempotently recover old bytes, including either interrupted rename window.

    Caller holds service.lock and has stopped only processes it owns. Unknown
    current/backup bytes are retained and rejected, never overwritten.
    """
    current, backup, failed = (_owned(path) for path in
        (journal.current, journal.sibling("old"), journal.sibling("failed")))
    old_hash = journal.plan["target_sha256"]
    current_hash = _digest(journal.binary(current))
    if current_hash == old_hash:
        _verify_bundle(journal, current)
        journal.mark("restarting_old")
        return
    if _digest(journal.binary(backup)) != old_hash:
        journal.mark("recovery_required", error="update_backup_invalid")
        raise AppError("integrity_failed", details={"reason": "update_backup_invalid"})
    _verify_bundle(journal, backup)
    if current.exists() and current_hash != journal.state.get("new_sha256"):
        journal.mark("recovery_required", error="update_current_changed")
        raise AppError("integrity_failed", details={"reason": "update_current_changed"})
    journal.mark("rolling_back")
    if current.exists():
        if failed.exists():
            raise AppError("integrity_failed", details={"reason": "update_failed_sibling_exists"})
        os.replace(current, failed)
        fault("failed_saved")
    journal.mark("restoring_old")
    os.replace(backup, current)
    fault("old_restored")
    journal.mark("restarting_old")


def _stage(journal, source):
    stage = _owned(journal.sibling("new"))
    journal.mark("staging")
    _remove_stage(stage)
    if journal.plan["platform"] == "win32":
        with source.open("rb") as incoming, stage.open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing, 1024*1024)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        expected = journal.plan["sha256"]
    else:
        if "/AppTranslocation/" in str(journal.current):
            raise AppError("capability_unavailable", details={"reason": "move_app_to_applications"})
        unpack = journal.root/("unpack-"+journal.ticket)
        _remove_stage(unpack)
        unpack.mkdir()
        try:
            subprocess.run(["/usr/bin/ditto", "-x", "-k", str(source), str(unpack)], check=True, capture_output=True, timeout=120)
            candidates = list(unpack.glob("*.app"))
            if len(candidates) != 1 or candidates[0].is_symlink() or not journal.binary(candidates[0]).is_file():
                raise AppError("integrity_failed", details={"reason": "update_bundle_layout"})
            subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(candidates[0])], check=True, capture_output=True, timeout=60)
            # ditto preserves symlinks and also supports a different-volume home.
            subprocess.run(["/usr/bin/ditto", str(candidates[0]), str(stage)], check=True, capture_output=True, timeout=120)
            expected = file_digest(journal.binary(stage))
        finally:
            _remove_stage(unpack)
    if _digest(journal.binary(stage)) != expected:
        raise AppError("integrity_failed", details={"reason": "update_stage_changed"})
    _verify_bundle(journal, stage)
    journal.mark("staged", new_sha256=expected)
    return stage


def install_plan(home, ticket, boot_id, *, executable=None, platform=sys.platform, frozen=None,
                 journal=None, fault=lambda phase: None):
    if not (getattr(sys, "frozen", False) if frozen is None else frozen):
        raise AppError("capability_unavailable", details={"reason": "installed_application_required"})
    current = Path(executable or sys.executable).resolve()
    plan = read_json(home/"updates"/"install.json")
    if not plan or plan.get("ticket") != ticket or plan.get("boot_id") != boot_id or plan.get("target") != str(current) or plan.get("platform") != platform:
        raise AppError("revision_conflict", details={"reason": "install_plan_changed"})
    identity = str(UUID(plan["download_id"]))
    source = home/"updates"/(identity+".verified")
    if source.is_symlink() or file_digest(source) != plan["sha256"] or file_digest(current) != plan.get("target_sha256"):
        raise AppError("integrity_failed", details={"reason": "verified_update_changed"})
    if platform not in {"win32", "darwin"}:
        raise AppError("capability_unavailable")
    journal = journal or InstallJournal(home, ticket)
    _verify_bundle(journal, journal.current)
    backup = _owned(journal.sibling("old"))
    if backup.exists():
        raise AppError("revision_conflict", details={"reason": "installation_already_started"})
    replacement = Replacement(journal.current, backup, journal)
    stage = _stage(journal, source)
    try:
        fault("staged")
        journal.mark("saving_old")
        os.replace(journal.current, backup)
        fault("old_saved")
        journal.mark("old_saved")
        journal.mark("replacing")
        os.replace(stage, journal.current)
        fault("new_replaced")
        journal.mark("replaced")
    except Exception:
        recover_files(journal)
        raise
    return replacement, plan
