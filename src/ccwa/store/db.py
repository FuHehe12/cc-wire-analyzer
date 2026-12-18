# feature_ids: REC-01, REC-04, NFR-04
"""Explicit SQLite lifecycle and deterministic fact digests."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from ccwa.core.errors import AppError


def now_us() -> int:
    return time.time_ns() // 1000


def canonical(value) -> str:
    from ccwa.core.schema import json_value
    return json.dumps(json_value(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def digest(value) -> bytes:
    return hashlib.sha256(canonical(value).encode("utf-8")).digest()


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if sqlite3.sqlite_version_info < (3, 51, 3):
        raise AppError("storage_unavailable", details={"reason": "sqlite_version"})
    if readonly:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.25)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=.25)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA trusted_schema=OFF")
    connection.execute("PRAGMA busy_timeout=250")
    if not readonly:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA wal_autocheckpoint=1000")
    return connection


@contextmanager
def opened(path: Path, *, readonly: bool = False):
    connection = connect(path, readonly=readonly)
    try:
        yield connection
    finally:
        connection.close()


@contextmanager
def transaction(connection):
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def integrity(connection) -> None:
    if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise AppError("integrity_failed", details={"reason": "sqlite_integrity"})
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise AppError("integrity_failed", details={"reason": "foreign_key"})


def schema_version(connection, expected: int = 1) -> None:
    actual = connection.execute("PRAGMA user_version").fetchone()[0]
    if actual != expected:
        raise AppError("source_unavailable", details={"reason": "unsupported_schema", "version": actual})


def backup(source: Path, target: Path) -> None:
    with opened(source, readonly=True) as src, opened(target) as dst:
        src.backup(dst)
        dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        # Full verification revisits index pages in row order. Keep a bounded
        # working set on this short-lived copy connection only.
        dst.execute("PRAGMA main.cache_size=-16384")
        integrity(dst)
