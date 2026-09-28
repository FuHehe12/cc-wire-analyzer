# feature_ids: REC-08
"""Observed file lengths, counted once; shared SQLite storage stays shared."""
import os
from pathlib import Path


def usage(root):
    root = Path(root)
    result = dict.fromkeys(("captures_bytes", "derived_bytes", "snapshots_and_jobs_bytes", "logs_bytes", "other_bytes"), 0)
    incomplete = 0
    def onerror(error):
        nonlocal incomplete
        incomplete += 1
    for directory, directories, files in os.walk(root, followlinks=False, onerror=onerror):
        parent = Path(directory)
        for name in list(directories):
            child = parent/name
            if child.is_symlink() or child.is_junction():
                directories.remove(name)
                incomplete += 1
        for name in files:
            path = parent/name
            try:
                if path.is_symlink():
                    incomplete += 1
                    continue
                size = path.stat().st_size
            except OSError:
                incomplete += 1
                continue
            parts = path.relative_to(root).parts
            if parts[0] in ("logs",) or name.startswith("usage.sqlite"):
                key = "logs_bytes"
            elif len(parts) == 1 and name in ("artifacts.sqlite", "artifacts.sqlite-wal", "artifacts.sqlite-shm"):
                key = "snapshots_and_jobs_bytes"
            elif name.startswith("derived.sqlite") or parts[0] == ".timeline-work":
                key = "derived_bytes"
            elif parts[0] in ("local", "imports") and ".staging" not in parts and name in ("raw.sqlite", "raw.sqlite-wal", "raw.sqlite-shm"):
                key = "captures_bytes"
            else:
                key = "other_bytes"
            result[key] += size
    return result | {"total_bytes": sum(result.values()), "complete": incomplete == 0, "unavailable_entries": incomplete}
