# feature_ids: CON-01, CON-05, NFR-05, NFR-07
"""Private launch file ownership survives service restarts, without killing clients."""
import hashlib
import os
from pathlib import Path
from uuid import UUID

from ccwa.app.files import read_json, write_json
from ccwa.app.update_process import ProcessIdentity


class LaunchArtifacts:
    def __init__(self, root, sid):
        self.root, self.sid = Path(root).resolve(), sid

    def event(self, plan, event):
        if not plan.files:
            return
        path = self.root / (plan.plan_id + ".json")
        if event == "removed":
            path.unlink(missing_ok=True)
            return
        if event == "prepared":
            identity = ProcessIdentity(os.getpid())
            try:
                state = {"format": 1, "plan_id": plan.plan_id, "phase": "prepared", "owner": identity.record(),
                    "files": {name: hashlib.sha256(data).hexdigest() for name, data in plan.files.items()}}
            finally:
                identity.close()
        else:
            state = read_json(path)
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

    def reap(self):
        unresolved = 0
        for path in self.root.glob("*.json"):
            try:
                if str(UUID(path.stem)) != path.stem or path.is_symlink() or path.resolve().parent != self.root or path.stat().st_size > 65536:
                    continue
                state = read_json(path)
                if not state or state.get("format") != 1 or state.get("plan_id") != path.stem:
                    continue
                phase = state.get("phase")
                if phase not in {"prepared", "owned_child", "exited"}:
                    unresolved += 1  # Dispatch interrupted or native intermediary.
                    continue
                if phase != "exited":
                    identity = ProcessIdentity(state["owner"]["pid"])
                    try:
                        if identity.record() == state["owner"] and not identity.exited():
                            continue
                    finally:
                        identity.close()
                directory = self.root / path.stem
                if directory.is_symlink() or directory.resolve() != directory:
                    unresolved += 1
                    continue
                files = state["files"]
                if not isinstance(files, dict) or set(files) - {"settings.json", "overlay.json"}:
                    unresolved += 1
                    continue
                if directory.exists():
                    entries = list(directory.iterdir())
                    if any(item.name not in files or item.is_symlink() or not item.is_file() or
                           item.stat().st_size > 1048576 or hashlib.sha256(item.read_bytes()).hexdigest() != files[item.name]
                           for item in entries):
                        unresolved += 1
                        continue
                    for item in entries:
                        item.unlink()
                    directory.rmdir()
                path.unlink()
            except (OSError, ValueError, KeyError, TypeError):
                unresolved += 1
            except Exception:
                unresolved += 1  # An unavailable OS identity cannot prove exit.
        return unresolved
