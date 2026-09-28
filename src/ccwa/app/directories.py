# feature_ids: CON-01, NFR-05, NFR-07
"""Native-only directory enrollment; HTTP accepts opaque tokens, never paths."""
import hashlib
import os
from pathlib import Path

from ccwa.app.files import HomeLock, read_json, write_json
from ccwa.core.errors import AppError


class Directories:
    def __init__(self, home, sid, *, test_root=None):
        self.home, self.sid, self.test_root = home, sid, test_root

    def entries(self):
        data = read_json(self.home / "directories.json") or {"directories": {}}
        if not isinstance(data.get("directories"), dict):
            raise AppError("storage_unavailable")
        return data["directories"]

    def enroll(self, selected):
        path = Path(selected).resolve(strict=True)
        if not path.is_dir() or self.test_root and not path.is_relative_to(self.test_root):
            raise AppError("bad_parameter", details={"field": "directory"})
        token = "cwd_"+hashlib.sha256(os.path.normcase(str(path)).encode()).hexdigest()
        lock = HomeLock(self.home / "directories.lock")
        if not lock.acquire():
            raise AppError("busy")
        try:
            values = self.entries()
            if token not in values and len(values) >= 64:
                raise AppError("input_too_large", details={"field": "directories", "maximum": 64})
            values[token] = {"path": str(path), "label": path.name or str(path.anchor)}
            write_json(self.home / "directories.json", {"directories": values}, self.sid)
            return {"cwd_token": token, "label": values[token]["label"]}
        finally:
            lock.close()

    def resolve(self, token):
        item = self.entries().get(token)
        if item is None:
            raise AppError("not_found", details={"field": "cwd_token"})
        try:
            path = Path(item["path"]).resolve(strict=True)
        except OSError:
            raise AppError("config_changed", details={"field": "cwd_token"}) from None
        expected = "cwd_"+hashlib.sha256(os.path.normcase(str(path)).encode()).hexdigest()
        if expected != token or not path.is_dir() or self.test_root and not path.is_relative_to(self.test_root):
            raise AppError("config_changed", details={"field": "cwd_token"})
        return path

    def public(self):
        return [{"cwd_token": token, "label": item["label"]} for token, item in self.entries().items()]
