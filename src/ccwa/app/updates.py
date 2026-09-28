# feature_ids: APP-01, APP-02, NFR-07
"""Explicit update jobs; only a checksum-verified file can become an install plan."""
import asyncio
import copy
import hashlib
import os
from pathlib import Path
import sys
import threading
from uuid import uuid4

from ccwa.app.files import read_json, write_json
from ccwa.app.update_source import ReleaseSource, RELEASES_PAGE, newer
from ccwa.app.update_journal import install_status
from ccwa.core.errors import AppError


def file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Updates:
    def __init__(self, home, sid, version, jobs, *, source=None, platform=sys.platform, frozen=None):
        self.root, self.sid, self.version, self.jobs = home/"updates", sid, version, jobs
        self.platform = platform
        self.frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
        self.source = source or ReleaseSource(version=version)
        self.lock = threading.RLock()
        self.release, self.ready, self.job_id = None, None, None
        self.phase, self.downloaded, self.last_error = "idle", 0, None
        self.last_error_reason = None

    def start(self):
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            ready = read_json(self.root/"verified.json")
        except (OSError, ValueError):
            ready = None
            self.last_error = "integrity_failed"
        if ready:
            from uuid import UUID
            try:
                ready["download_id"] = str(UUID(ready["download_id"]))
                path = self.root/(ready["download_id"]+".verified")
                if (ready["platform"] == self.platform
                        and not path.is_symlink() and path.is_file() and file_digest(path) == ready["sha256"]
                        and path.stat().st_size == ready["asset"]["size"]):
                    if newer(ready["version"], self.version):
                        self.ready, self.phase = ready, "ready"
                        self.downloaded = path.stat().st_size
                    elif ready["version"] != self.version:
                        self.last_error = "integrity_failed"
                else:
                    self.last_error = "integrity_failed"
            except (KeyError, ValueError, OSError, TypeError):
                self.last_error = "integrity_failed"
        if self.last_error:
            self.last_error_reason = "verified_update_changed"
        for operation in ("ui.update.check", "ui.update.download"):
            self.jobs.register(operation, self.run_job, phases=("validate", "process", "publish"), external=True)
        return self

    def status(self):
        with self.lock:
            install = install_status(self.root.parent)
            selected = self.ready if self.ready else self.release
            return {"phase": self.phase, "current_version": self.version,
                "latest_version": selected["version"] if selected else None,
                "has_update": newer(selected["version"], self.version) if selected else False,
                "notes": self.release["notes"] if self.release else "", "release_page": RELEASES_PAGE,
                "asset_name": selected["asset"]["name"] if selected else None,
                "total_bytes": selected["asset"]["size"] if selected else 0, "downloaded_bytes": self.downloaded,
                "sha256_verified": self.ready is not None, "download_id": self.ready["download_id"] if self.ready else None,
                "can_apply": bool(self.frozen and self.ready and newer(self.ready["version"], self.version) and not install["recovery_required"]),
                "apply_reason": "source_run" if not self.frozen else "installation_pending" if install["recovery_required"] else "not_verified" if not self.ready else "",
                "job_id": self.job_id, "last_error": self.last_error, "last_error_reason": self.last_error_reason, **install}

    def clear_downloads(self):
        """Only UUID-named files in this component's private directory are owned."""
        from uuid import UUID
        for path in self.root.iterdir():
            if path.suffix not in {".part", ".verified"} or path.is_symlink() or not path.is_file():
                continue
            try:
                if str(UUID(path.stem)) != path.stem:
                    continue
            except ValueError:
                continue
            path.unlink()

    def submit(self, operation, arguments):
        with self.lock:
            if install_status(self.root.parent)["recovery_required"]:
                raise AppError("busy", details={"reason": "installation_pending"})
            if self.job_id and self.jobs.get(self.job_id)["state"] in {"queued", "running"}:
                raise AppError("busy")
            if operation == "ui.update.download" and (not self.release or not newer(self.release["version"], self.version)):
                raise AppError("revision_conflict", details={"reason": "check_new_version_first"})
            context = arguments["_context"]
            job = self.jobs.submit(context["reservation"], args_safe={}, object_ref={"type": "update"},
                control_session_id=context["owner"])
            self.job_id = job["job_id"]
            return job

    async def execute(self, operation, arguments):
        if operation == "ui.update.acknowledge":
            from ccwa.app.update_journal import acknowledge_recovery
            await asyncio.to_thread(acknowledge_recovery, self.root.parent,
                arguments["_body"]["expected_install_error"], self.sid)
            return self.status()
        return await asyncio.to_thread(self.status if operation == "ui.update.status" else self.submit,
            *(() if operation == "ui.update.status" else (operation, arguments)))

    def run_job(self, context, body):
        temporary = None
        try:
            context.checkpoint("validate", 0)
            with self.lock:
                self.phase, self.last_error = "checking" if context.operation_id.endswith("check") else "downloading", None
                self.last_error_reason = None
                self.downloaded = 0
            if context.operation_id == "ui.update.check":
                release = self.source.latest(self.platform)
                context.checkpoint("process", 1, 1)
                with self.lock:
                    self.release = release
                    self.phase = "ready" if self.ready and self.ready["version"] == release["version"] else "checked"
                    if self.ready and self.ready["version"] != release["version"]:
                        self.ready = None
                        (self.root/"verified.json").unlink(missing_ok=True)
            else:
                with self.lock:
                    release = copy.deepcopy(self.release)
                    self.ready = None
                    (self.root/"verified.json").unlink(missing_ok=True)
                self.clear_downloads()
                identity = str(uuid4())
                temporary = self.root/(identity+".part")
                def progress(count, total):
                    context.checkpoint("process", count, total, unit="bytes")
                    with self.lock:
                        self.downloaded = count
                expected = self.source.download(release, temporary, progress)
                context.checkpoint("publish", 0, 1, cancellable=False)
                final = self.root/(identity+".verified")
                os.rename(temporary, final)
                ready = {"download_id": identity, "version": release["version"], "asset": release["asset"],
                    "sha256": expected, "platform": self.platform}
                write_json(self.root/"verified.json", ready, self.sid)
                with self.lock:
                    self.ready, self.phase = ready, "ready"
            context.checkpoint("publish", 1, 1, cancellable=False)
            return {"kind": "update", **self.status()}
        except BaseException as error:
            with self.lock:
                self.phase = "error"
                self.last_error = error.code if isinstance(error, AppError) else "update_interrupted"
                # Only application-defined reasons, never exception strings or URLs.
                reason = error.details.get("reason") if isinstance(error, AppError) else None
                self.last_error_reason = reason if reason in {
                    "update_source_denied", "update_source_http_error", "update_source_unavailable",
                    "update_asset_or_checksums_missing", "invalid_release_metadata",
                    "update_checksum_missing_or_invalid", "update_download_timeout", "update_checksum_mismatch"
                } else self.last_error
            raise
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def prepare_install(self, download_id, boot_id):
        with self.lock:
            if not self.frozen or self.platform not in {"win32", "darwin"}:
                raise AppError("capability_unavailable", details={"reason": "installed_application_required"})
            if not self.ready or self.ready["download_id"] != download_id or not newer(self.ready["version"], self.version):
                raise AppError("revision_conflict", details={"reason": "verified_update_required"})
            path = self.root/(download_id+".verified")
            if path.is_symlink() or file_digest(path) != self.ready["sha256"]:
                self.ready = None
                raise AppError("integrity_failed", details={"reason": "verified_update_changed"})
            if install_status(self.root.parent)["recovery_required"]:
                raise AppError("busy", details={"reason": "installation_pending"})
            from ccwa.app.update_cleanup import cleanup_terminal
            if not cleanup_terminal(self.root.parent):
                raise AppError("busy", details={"reason": "update_cleanup_pending"})
            ticket = str(uuid4())
            executable = Path(sys.executable).resolve()
            plan = {**self.ready, "ticket": ticket, "boot_id": boot_id, "target": str(executable),
                "target_sha256": file_digest(executable), "previous_version": self.version}
            write_json(self.root/"install.json", plan, self.sid)
            write_json(self.root/"install-state.json", {"format": 1, "ticket": ticket,
                "phase": "prepared", "error": None, "history": []}, self.sid)
            self.phase = "applying"
            return {"ticket": ticket, "version": plan["version"], "download_id": download_id}
