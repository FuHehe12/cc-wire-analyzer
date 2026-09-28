# feature_ids: TOOL-06, CON-03, NFR-05, NFR-06, NFR-07
"""Private five-entry upstream history and revision-checked namespace restore."""
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.launch.config_patch import MISSING, document, patch_field


def revision(raw):
    return hashlib.sha256(raw).hexdigest()


class UpstreamHistory:
    def __init__(self, guard, root, *, write, clock):
        self.guard, self.root, self.write, self.clock = guard, Path(root), write, clock
        self.observed_revision = None

    def entries(self):
        path = self.root / "history.json"
        try:
            if path.stat().st_size > 1048576:
                raise AppError("storage_unavailable")
            values = json.loads(path.read_bytes())
        except FileNotFoundError:
            return []
        except (ValueError, UnicodeError, OSError):
            raise AppError("storage_unavailable") from None
        if not isinstance(values, list) or len(values) > 5 or any(not isinstance(item, dict) or
                not {"entry_id", "recorded_at", "digest", "env"} <= item.keys() or
                not isinstance(item["env"], dict) or any(not key.startswith("ANTHROPIC_") or not isinstance(value, str)
                    for key, value in item["env"].items()) for item in values):
            raise AppError("storage_unavailable")
        return values

    def observe(self):
        if self.guard.lease:
            return
        raw = self.guard._read()
        current = revision(raw)
        if current == self.observed_revision:
            return
        env = document(raw)[1].get("env", {})
        if not isinstance(env, dict):
            raise AppError("client_config_invalid")
        env = {key: value for key, value in env.items() if key.startswith("ANTHROPIC_")}
        if any(not isinstance(value, str) for value in env.values()) or len(json.dumps(env)) > 131072:
            raise AppError("client_config_invalid")
        if env.get("ANTHROPIC_BASE_URL"):
            self.guard.target_check(env["ANTHROPIC_BASE_URL"])
        digest = revision(json.dumps(env, sort_keys=True, ensure_ascii=True).encode())
        entries = self.entries()
        if not any(item["digest"] == digest for item in entries):
            entries.insert(0, {"entry_id": str(uuid4()), "recorded_at": self.clock(), "digest": digest, "env": env})
            self.root.mkdir(parents=True, exist_ok=True)
            self.write(self.root / "history.json", json.dumps(entries[:5], ensure_ascii=True).encode())
        self.observed_revision = current

    def public(self):
        from urllib.parse import urlsplit
        values = []
        for item in self.entries():
            env = item["env"]
            url = urlsplit(env.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com")
            values.append({"history_id": item["entry_id"], "recorded_at": item["recorded_at"],
                "upstream_host": url.hostname, "model": env.get("ANTHROPIC_MODEL"),
                "credential_configured": bool(env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN")),
                "fields": sorted(env)})
        return values

    def restore(self, history_id, expected_revision):
        if self.guard.lease is not None:
            raise AppError("recording_active")
        selected = next((item for item in self.entries() if item["entry_id"] == history_id), None)
        if selected is None:
            raise AppError("not_found")
        env = selected["env"]
        if env.get("ANTHROPIC_BASE_URL"):
            self.guard.target_check(env["ANTHROPIC_BASE_URL"])
        self.guard._lock()
        try:
            raw = self.guard._read()
            if revision(raw) != expected_revision:
                raise AppError("config_changed")
            values = document(raw)[1].get("env", {})
            if not isinstance(values, dict):
                raise AppError("client_config_invalid")
            keys = sorted({key for key in values if key.startswith("ANTHROPIC_")} | set(env))
            patched, changed = raw, []
            for key in keys:
                before, after = values.get(key, MISSING), env.get(key, MISSING)
                if before != after:
                    patched = patch_field(patched, ("env", key), before, after)
                    changed.append(key)
            if changed:
                self.root.mkdir(parents=True, exist_ok=True)
                backup_id = str(uuid4())
                self.write(self.root / f"restore-{backup_id}.json", raw)
                if self.guard._read() != raw:
                    raise AppError("config_changed")
                self.guard.replace_config(self.guard.path, patched)
                if self.guard._read() != patched:
                    raise AppError("config_changed")
                backups = sorted(self.root.glob("restore-*.json"), key=lambda path: path.stat().st_mtime_ns, reverse=True)
                for path in backups[5:]:
                    path.unlink()
            return {"status": "restored" if changed else "already_restored", "changed_fields": changed,
                "observed_config_revision": revision(patched), "requires_restart": True}
        finally:
            self.guard.lock.close()
            self.guard.lock = None
