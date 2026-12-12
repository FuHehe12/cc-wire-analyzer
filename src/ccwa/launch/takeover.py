# feature_ids: CON-03, CON-05, NFR-05, NFR-06
"""Durable single-field leases; never restore a whole client configuration."""
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.launch.config_patch import MISSING, document, field_value, patch_field

FIELD = ("env", "ANTHROPIC_BASE_URL")


class Takeover:
    def __init__(self, config_path: Path, root: Path, boot_id: str, legacy_homes,
                 *, lock_factory, private_write, target_check, restore_check, replace_config=None):
        self.path, self.root, self.boot_id = config_path, root, boot_id
        self.legacy_homes = tuple(legacy_homes)
        self.lock_factory, self.write, self.target_check = lock_factory, private_write, target_check
        self.restore_check = restore_check
        self.replace_config = replace_config or private_write
        self.lease = None
        self.lock = None
        self.last_result = None

    def _read(self):
        try:
            if self.path.stat().st_size > 1024 * 1024:
                raise AppError("client_config_invalid")
            raw = self.path.read_bytes()
        except FileNotFoundError:
            raw = b"{}\n"
        document(raw)
        return raw

    def _persist(self):
        self.root.mkdir(parents=True, exist_ok=True)
        data = json.dumps(self.lease, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.write(self.root / "lease.json", data)

    def _lock(self):
        # Canonical config identity determines the same inode across data homes.
        identity = os.path.normcase(str(self.path.resolve()))
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.lock_factory(self.path.parent / (".ccwa-" + digest[:24] + ".lock"))
        if not lock.acquire():
            raise AppError("takeover_conflict")
        self.lock = lock
        return digest

    def _old_owner(self, value):
        for root in self.legacy_homes:
            marker = root / ".patched"
            try:
                if marker.stat().st_size > 65536:
                    raise AppError("takeover_conflict")
                record = json.loads(marker.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except (ValueError, OSError, RecursionError):
                raise AppError("takeover_conflict") from None
            if not isinstance(record, dict) or record.get("listen") == value:
                raise AppError("takeover_conflict")

    def acquire(self, patched: str, owner: str, session_id: str):
        if self.lease is not None:
            raise AppError("takeover_conflict")
        identity = self._lock()
        try:
            for attempt in range(2):
                config_present = self.path.exists()
                raw = self._read()
                original = field_value(raw)
                self._old_owner(original)
                warnings = []
                if original is not MISSING:
                    if not isinstance(original, str):
                        raise AppError("client_config_invalid")
                    warnings = list(self.target_check(original) or ())
                patched_bytes = patch_field(raw, FIELD, original, patched)
                lease_id = str(uuid4())
                self.lease = {"lease_id": lease_id, "control_session_id": owner,
                    "recording_session_id": session_id, "boot_id": self.boot_id, "client": "claude",
                    "config_identity": identity, "original_present": original is not MISSING,
                    "original_value": None if original is MISSING else original,
                    "config_present": config_present, "patched_sha256": hashlib.sha256(patched_bytes).hexdigest(),
                    "env_present": "env" in document(raw)[1], "patched_value": patched,
                    "backup_id": lease_id, "state": "prepared", "warnings":warnings}
                self.root.mkdir(parents=True, exist_ok=True)
                self.write(self.root / f"backup-{lease_id}.json", raw)
                self._persist()
                if self._read() != raw or self.path.exists() != config_present:
                    self.lease = None
                    (self.root / "lease.json").unlink(missing_ok=True)
                    if attempt == 0:
                        continue
                    raise AppError("config_changed")
                self.replace_config(self.path, patched_bytes)
                if field_value(self._read()) != patched:
                    raise AppError("config_changed")
                self.lease["state"] = "active"
                self._persist()
                self.last_result = None
                # Only owned backups are retained; never enumerate/delete client data.
                backups = sorted(self.root.glob("backup-*.json"), key=lambda item: item.stat().st_mtime_ns, reverse=True)
                for item in backups[5:]:
                    item.unlink()
                return dict(self.lease)
        except BaseException:
            if self.lease is None:
                self.lock.close()
                self.lock = None
            else:
                self.lease["state"] = "restore_pending"
                self._persist()
            raise

    def release(self):
        if self.lease is None:
            return {"lease_id": None, "status": "already_restored"}
        lease = self.lease
        result = {"lease_id": lease["lease_id"], "status": "retry_required"}
        try:
            raw = self._read()
            if field_value(raw) != lease["patched_value"]:
                result["status"] = "external_change"
            else:
                original = lease["original_value"] if lease["original_present"] else MISSING
                if original is not MISSING:
                    # Restoring a previously validated value must work offline.
                    # Still reject literals/known listeners without DNS.
                    self.restore_check(original)
                updated = patch_field(raw, FIELD, lease["patched_value"], original)
                if not lease["env_present"] and document(updated)[1].get("env") == {}:
                    updated = patch_field(updated, ("env",), {}, MISSING)
                if self._read() != raw:
                    raise AppError("config_changed")
                if (lease.get("config_present") is False and document(updated)[1] == {} and
                        hashlib.sha256(raw).hexdigest() == lease.get("patched_sha256") and not self.path.is_symlink()):
                    self.path.unlink()
                else:
                    self.replace_config(self.path, updated)
                if field_value(self._read()) != original:
                    raise AppError("config_changed")
                result["status"] = "restored"
            (self.root / "lease.json").unlink(missing_ok=True)
            self.lease = None
            if self.lock is not None:
                self.lock.close()
                self.lock = None
        except (OSError, AppError) as error:
            result["error"] = error.code if isinstance(error, AppError) else "storage_unavailable"
            lease["state"] = "restore_pending"
            try:
                self._persist()
            except OSError:
                result["error"] = "storage_unavailable"
        self.last_result = result
        return result

    def recover(self):
        marker = self.root / "lease.json"
        if not marker.exists():
            return {"lease_id": None, "status": "already_restored"}
        if self.lease is not None:
            raise AppError("takeover_conflict")
        identity = self._lock()
        try:
            # Another instance may have completed recovery before lock acquisition.
            try:
                if marker.stat().st_size > 65536:
                    raise AppError("client_config_invalid")
                _, lease = document(marker.read_bytes())
            except FileNotFoundError:
                return {"lease_id": None, "status": "already_restored"}
            if lease.get("config_identity") != identity:
                raise AppError("config_changed")
            if (lease.get("client") != "claude"
                    or lease.get("state") not in ("prepared", "active", "restore_pending")
                    or any(not isinstance(lease.get(k), str) or not lease[k] for k in
                           ("lease_id", "patched_value", "control_session_id", "recording_session_id"))
                    or type(lease.get("env_present")) is not bool
                    or type(lease.get("original_present")) is not bool
                    or lease["original_present"] and not isinstance(lease.get("original_value"), str)
                    or "config_present" in lease and type(lease["config_present"]) is not bool):
                raise AppError("client_config_invalid")
            self.lease = lease
        finally:
            if self.lease is None:
                self.lock.close()
                self.lock = None
        return self.release()

    def inspect_external_change(self):
        if self.lease is not None and field_value(self._read()) != self.lease["patched_value"]:
            owner = self.lease["control_session_id"]
            return owner, self.release()
        return None

    def close(self):
        result = self.release()
        if result["status"] == "retry_required":
            raise AppError("config_changed")
