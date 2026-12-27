# feature_ids: CON-01, CON-05, NFR-05, NFR-07
"""Private launch file ownership survives service restarts, without killing clients."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from threading import RLock
from uuid import UUID

from ccwa.app.files import read_json, write_json
from ccwa.app.update_process import ProcessIdentity
from ccwa.core.errors import AppError


def _canonical(value):
    return isinstance(value, str) and str(UUID(value)) == value


def _inspect(path, *, directory=False):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Redirected launch path")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Invalid launch directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Invalid launch file")
    return info


def _owner_alive(owner):
    if (not isinstance(owner, dict) or set(owner) != {"pid", "created"} or
            type(owner["pid"]) is not int or not 0 < owner["pid"] <= 0x7fffffff or
            not isinstance(owner["created"], str) or not re.fullmatch(r"[0-9]+(:[0-9]+)?", owner["created"])):
        raise ValueError("Invalid launch identity")
    identity = ProcessIdentity(owner["pid"])
    try:
        return identity.record() == owner and not identity.exited()
    finally:
        identity.close()


def _entries(directory, files):
    if (not isinstance(files, dict) or not files or set(files) - {"settings.json", "overlay.json"} or
            any(not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value) for value in files.values())):
        raise ValueError("Invalid launch inventory")
    try:
        _inspect(directory, directory=True)
    except FileNotFoundError:
        return None
    entries = {}
    for item in directory.iterdir():
        if item.name not in files:
            raise ValueError("Unowned launch file")
        info = _inspect(item)
        if info.st_size > 1048576 or hashlib.sha256(item.read_bytes()).hexdigest() != files[item.name]:
            raise ValueError("Changed launch file")
        entries[item.name] = (info.st_dev, info.st_ino, info.st_mtime_ns)
    return entries


class LaunchArtifacts:
    def __init__(self, root, sid):
        self.root, self.sid = Path(root).absolute(), sid
        self.lock = RLock()

    def event(self, plan, event):
        if not plan.files:
            return
        with self.lock:
            _inspect(self.root, directory=True)
            self._event(plan, event)

    def _event(self, plan, event):
        path = self.root / (plan.plan_id + ".json")
        if event == "removed":
            path.unlink(missing_ok=True)
            return
        if event == "prepared":
            identity = ProcessIdentity(os.getpid())
            try:
                state = {"format": 1, "plan_id": plan.plan_id, "phase": "prepared", "owner": identity.record(),
                    "client": getattr(getattr(plan, "inspected", None), "client", None),
                    "launch_id": getattr(plan, "launch_id", None),
                    "files": {name: hashlib.sha256(data).hexdigest() for name, data in plan.files.items()}}
            finally:
                identity.close()
        else:
            state, _ = self._load(path)
            state["phase"] = event
            if event == "started" and plan.handle.reliable_identity:
                child = plan.handle.opaque
                if child.poll() is not None:
                    state["phase"] = "exited"
                else:
                    identity = ProcessIdentity(plan.handle.pid)
                    try:
                        # The retained Popen handle proves whether its PID could
                        # already have been reused while this probe was opened.
                        if child.poll() is not None:
                            state["phase"] = "exited"
                        elif identity.marker is not None:
                            state["owner"] = identity.record()
                            state["phase"] = "owned_child"
                    finally:
                        identity.close()
        write_json(path, state, self.sid)

    def _paths(self):
        try:
            _inspect(self.root, directory=True)
        except FileNotFoundError:
            return ()
        return sorted(self.root.glob("*.json"))

    def _load(self, path):
        if not _canonical(path.stem) or path.name != path.stem + ".json":
            raise ValueError("Invalid journal name")
        _inspect(self.root, directory=True)
        info = _inspect(path)
        state = read_json(path)
        if not state or state.get("format") != 1 or state.get("plan_id") != path.stem:
            raise ValueError("Invalid journal")
        return state, info

    def _remove(self, path, state, entries):
        directory = self.root / path.stem
        if self._load(path)[0] != state or _entries(directory, state["files"]) != entries:
            raise ValueError("Launch changed")
        if entries is not None:
            for name in entries:
                (directory / name).unlink()
            directory.rmdir()
        path.unlink()

    def reap(self):
        with self.lock:
            try:
                journals = self._paths()
            except (OSError, ValueError):
                return 1
            unresolved = 0
            for path in journals:
                try:
                    state, _ = self._load(path)
                    phase = state.get("phase")
                    if phase not in {"prepared", "owned_child", "exited"}:
                        unresolved += 1  # Dispatch interrupted or native intermediary.
                        continue
                    if phase != "exited" and _owner_alive(state["owner"]):
                        continue
                    self._remove(path, state, _entries(self.root / path.stem, state["files"]))
                except Exception:
                    unresolved += 1  # An unavailable OS identity cannot prove exit.
            return unresolved

    def _review(self, path, active, local):
        state, info = self._load(path)
        if state.get("phase") not in {"dispatching", "started"}:
            return None
        # A live service may only offer its own interrupted request to the
        # originating UI session. Never infer a client's exit from that of its launcher.
        alive = _owner_alive(state["owner"])
        if alive or path.stem in local:
            if not (alive and state["owner"]["pid"] == os.getpid() and local.get(path.stem)):
                return None
        launch = state.get("launch_id")
        if launch is not None and not _canonical(launch):
            raise ValueError("Invalid launch")
        # Legacy journals cannot disambiguate lines. Keep them until all launches are released.
        blocked = "active_line" if active and (not launch or launch in active or None in active) else None
        entries = None
        if not blocked:
            try:
                entries = _entries(self.root / path.stem, state["files"])
            except (OSError, ValueError, KeyError):
                blocked = "files_changed"
        stamp = json.dumps([state, info.st_ino, info.st_mtime_ns, entries, blocked], sort_keys=True)
        client = state.get("client")
        return {"plan_id": path.stem, "client": client if client in ("claude", "opencode", "dsh") else None,
            "recorded_at": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
            "state": "outcome_unknown", "blocked": blocked,
            "revision": hashlib.sha256(stamp.encode()).hexdigest()}, state, entries

    def interrupted(self, active=(), local=None):
        with self.lock:
            items = []
            try:
                journals = self._paths()
            except (ValueError, OSError):
                return items
            for path in journals:
                try:
                    review = self._review(path, active, local or {})
                    if review:
                        items.append(review[0])
                except (AppError, OSError, ValueError, KeyError, TypeError, OverflowError):
                    continue  # No verified identity, no cleanup offer.
            return sorted(items, key=lambda item: item["recorded_at"], reverse=True)

    def confirm_cleanup(self, plan_id, expected_revision, active=(), local=None):
        with self.lock:
            try:
                if not _canonical(plan_id):
                    raise AppError("not_found")
                path = self.root / (plan_id + ".json")
                review = self._review(path, active, local or {})
                if not review or review[0]["revision"] != expected_revision:
                    raise AppError("config_changed")
                item, state, entries = review
                if item["blocked"]:
                    raise AppError("busy" if item["blocked"] == "active_line" else "config_changed")
                self._remove(path, state, entries)
            except (FileNotFoundError, ValueError, KeyError, TypeError, OverflowError):
                raise AppError("config_changed") from None
            except OSError:
                raise AppError("storage_unavailable") from None
            return {"status": "cleaned"}
