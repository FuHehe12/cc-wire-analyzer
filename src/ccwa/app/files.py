# feature_ids: APP-03, NFR-05, NFR-07
"""Owned runtime files, atomic writes and an OS-held single-writer lock."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from ccwa.core.errors import AppError


def current_user_sid() -> str | None:
    if sys.platform != "win32":
        return None
    result = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"],
                            capture_output=True, check=True, timeout=5,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    match = re.search(rb"S-1-(?:\d+-)+\d+", result.stdout)
    if not match:
        raise AppError("storage_unavailable", message="Cannot establish private runtime permissions")
    return match.group().decode("ascii")


def private_file(path: Path, sid: str | None) -> None:
    if sys.platform == "win32":
        if sid is None:
            raise AppError("storage_unavailable", message="Missing current-user file identity")
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(F)"],
                       capture_output=True, check=True, timeout=5,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        path.chmod(0o600)


def write_json(path: Path, data: dict, sid: str | None) -> None:
    """Set private permissions while empty, then write and atomically replace."""
    write_bytes(path, json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"), sid)


def write_bytes(path: Path, data: bytes, sid: str | None) -> None:
    _atomic_write(path, data, sid, preserve_permissions=False)


def write_user_config(path: Path, data: bytes, sid: str | None) -> None:
    """Keep the user's access policy; backups and runtime files stay private."""
    _atomic_write(path, data, sid, preserve_permissions=True)


def _atomic_write(path, data, sid, *, preserve_permissions):
    fd, name = tempfile.mkstemp(prefix=".ccwa-", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            private_file(temporary, sid)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if preserve_permissions:
            from ccwa.app.file_permissions import replace_user_file
            replace_user_file(temporary, path)
        else:
            deadline = time.monotonic()+1
            while True:
                try:
                    temporary.replace(path)
                    break
                except OSError as error:
                    # Ordinary Windows readers deny delete-sharing briefly.
                    # Retry the same durable private file; never delete target.
                    if sys.platform != "win32" or getattr(error, "winerror", None) not in {5, 32, 33} or time.monotonic() >= deadline:
                        raise
                    time.sleep(.025)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path: Path) -> dict | None:
    try:
        if path.stat().st_size > 65536:
            raise ValueError("Oversized runtime metadata")
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except RecursionError:
        raise ValueError("Runtime metadata nested too deeply") from None
    if not isinstance(value, dict):
        raise ValueError("Runtime metadata must be an object")
    return value


class HomeLock:
    """Keep the handle open; never unlink the lock inode on release."""
    def __init__(self, path: Path):
        self.path = path
        self.stream = None

    def acquire(self) -> bool:
        stream = self.path.open("a+b")
        if stream.seek(0, 2) == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            stream.close()
            return False
        self.stream = stream
        return True

    def close(self) -> None:
        if self.stream is not None:
            self.stream.close()
            self.stream = None
