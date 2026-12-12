# feature_ids: REC-01, REC-09, NFR-04
"""Bounded lost-write summaries, retried only by the fact writer."""
from collections import OrderedDict
import errno
from itertools import islice
import sqlite3
import threading
import time

from ccwa.core.errors import AppError
from ccwa.store.db import canonical


def failure_reason(error):
    if isinstance(error, AppError):
        return error.code
    code = getattr(error, "sqlite_errorcode", 0) & 255
    if code == sqlite3.SQLITE_FULL or getattr(error, "errno", None) == errno.ENOSPC:
        return "disk_full"
    if code in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM, sqlite3.SQLITE_AUTH) or isinstance(error, PermissionError):
        return "permission_denied"
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or (
        isinstance(error, sqlite3.OperationalError) and str(error) in ("database is locked", "database table is locked")):
        return "database_busy"
    return "storage_unavailable"


class CaptureRecovery:
    def __init__(self, max_count, max_bytes):
        self.max_count, self.max_bytes = max_count, max_bytes
        self.pending, self.bytes, self.dropped = OrderedDict(), 0, 0

        # Fair retries rotate pending. Keep first-failure order separately.
        self._since = OrderedDict()
        self._stats_lock = threading.Lock()

    def backlog(self):
        with self._stats_lock:
            oldest = next(iter(self._since.values()), None)
            age = None if oldest is None else (time.monotonic_ns()-oldest)//1_000_000
            return {"pending_recovery": len(self._since), "oldest_recovery_ms": age}

    def _forget(self, key):
        self.bytes -= self.pending.pop(key)["bytes"]
        with self._stats_lock:
            del self._since[key]

    def remember(self, messages, reason):
        for kind, handle, data, _ in messages:
            key = str(handle.key.exchange_id)
            entry = self.pending.get(key)
            if entry is None:
                if len(self.pending) >= self.max_count or self.bytes+2048 > self.max_bytes:
                    self.dropped += 1
                    continue
                entry = {"handle": handle, "begin": None, "finish": None, "reason": reason, "bytes": 2048}
                self.pending[key] = entry
                with self._stats_lock:
                    self._since[key] = time.monotonic_ns()
                self.bytes += 2048
            if kind == "begin" and entry["begin"] is None:
                size = len(canonical({k: str(v) if k == "exchange_id" else v for k,v in vars(data["meta"]).items()}).encode())
                if self.bytes+size > self.max_bytes:
                    self.dropped += 1
                    self._forget(key)
                    continue
                entry["begin"] = data
                self.bytes += size
                entry["bytes"] += size
            elif kind == "finish":
                entry["finish"] = data

    def identities_for(self, days):
        """Called by the writer barrier, while these days are blocked."""
        identities = []
        for entry in self.pending.values():
            handle = entry["handle"]
            if (str(handle.key.source_id), handle.day) in days:
                identities.append({"source_id": str(handle.key.source_id),
                    "exchange_id": str(handle.key.exchange_id), "day": handle.day})
        return identities

    def retry(self, catalog, open_day, fault, *, blocked=()):
        recovered = 0
        for key, entry in list(islice(self.pending.items(), 32)):
            # A locked day or failed write must not monopolize the next pass.
            self.pending.move_to_end(key)
            handle = entry["handle"]
            if (str(handle.key.source_id), handle.day) in blocked:
                continue
            state = catalog.recovery_state(handle.key, handle.day)
            if state == "deleted":
                self._forget(key)
                continue
            if state == "busy":
                continue
            raw = open_day(handle.day)
            try:
                record = raw.record(handle.key.exchange_id)
            except AppError as error:
                if error.code != "not_found":
                    raise
                record = None
            messages = []
            if record is None:
                begin = entry["begin"]
                if begin is None:
                    # A rejected reservation cannot be reconstructed without its metadata.
                    self.dropped += 1
                    self._forget(key)
                    continue
                begin["ingest_seq"] = catalog.reserve(handle.key, handle.day)
                messages.append(("begin", handle, begin))
            terminal = record and any(e["kind"] == "exchange_end" for e in record["events"])
            if not terminal:
                if entry["finish"] is not None:
                    messages.append(("finish", handle, entry["finish"] | {"abandoned": entry["reason"]}))
                elif record is None or record["capture_state"] == "recording":
                    messages.append(("interrupt", handle, {}))
            if messages:
                fault("before_raw_commit", messages)
                raw.commit(messages)
                fault("after_raw_commit", messages)
            catalog.confirm(handle.key)
            handle.failed = False
            self._forget(key)
            recovered += 1
        return recovered
