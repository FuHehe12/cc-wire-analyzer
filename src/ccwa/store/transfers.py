# feature_ids: REC-07, TOOL-02, NFR-07
"""Controlled resumable upload and download identities; never user paths."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import threading
from uuid import uuid4

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import parse_uuid
from ccwa.store.bundle import file_hash
from ccwa.store.db import canonical, opened, transaction


class Transfers:
    def __init__(self, artifacts, *, max_bytes=20*1024**3):
        self.artifacts, self.path = artifacts, artifacts.path
        self.root = artifacts.root/"transfers"
        self.max_bytes = max_bytes
        self._lock = threading.Lock()

    def start(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with opened(self.path) as connection:
            connection.executescript("""
              CREATE TABLE IF NOT EXISTS transfers(id TEXT PRIMARY KEY,kind TEXT NOT NULL,filename TEXT NOT NULL,
                size INTEGER NOT NULL,received INTEGER NOT NULL,sha256 TEXT,state TEXT NOT NULL,expires_at INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS upload_chunks(id TEXT REFERENCES transfers ON DELETE CASCADE,
                start INTEGER,end INTEGER,sha256 TEXT NOT NULL,PRIMARY KEY(id,start));
              CREATE TABLE IF NOT EXISTS management_results(id TEXT PRIMARY KEY,data_json TEXT NOT NULL,expires_at INTEGER NOT NULL);
            """)
        self.cleanup()
        return self

    def _path(self, transfer_id, kind):
        sid = str(parse_uuid(transfer_id, "transfer_id"))
        path = self.root/(sid+(".upload" if kind == "upload" else ".download"))
        if path.is_symlink() or not path.resolve().is_relative_to(self.root.resolve()):
            raise AppError("integrity_failed")
        return path

    @staticmethod
    def _display_name(value):
        if not isinstance(value, str) or len(value) > 256 or any(ord(c) < 32 for c in value):
            raise bad_parameter("filename", "invalid_display_name")
        # Filename is display metadata only, including any supplied separators.
        return value

    def upload_chunk(self, upload_id, content_range, chunk_sha256, body, *, filename=""):
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range or "")
        if not match or not isinstance(body, bytes):
            raise bad_parameter("Content-Range", "invalid_chunk_range")
        start, end, total = map(int, match.groups())
        end += 1
        if not 0 <= start < end <= total <= self.max_bytes or end-start != len(body) or len(body) > 1024*1024:
            raise bad_parameter("Content-Range", "invalid_chunk_size")
        if not isinstance(chunk_sha256, str) or not re.fullmatch("[0-9a-f]{64}", chunk_sha256) or hashlib.sha256(body).hexdigest() != chunk_sha256:
            raise AppError("integrity_failed", details={"reason": "upload_chunk_hash"})
        filename = self._display_name(filename)
        sid = str(parse_uuid(upload_id, "upload_id")) if upload_id else str(uuid4())
        path = self._path(sid, "upload")
        stamp = self.artifacts.clock_us()
        with self._lock, opened(self.path) as connection, transaction(connection):
            row = connection.execute("SELECT * FROM transfers WHERE id=?", (sid,)).fetchone()
            if row is None:
                if start:
                    raise bad_parameter("Content-Range", "first_chunk_must_start_at_zero")
                connection.execute("INSERT INTO transfers VALUES(?,'upload',?,?,0,NULL,'partial',?)", (sid, filename, total, stamp+86400_000_000))
                row = connection.execute("SELECT * FROM transfers WHERE id=?", (sid,)).fetchone()
            if row["kind"] != "upload" or row["size"] != total or row["expires_at"] <= stamp:
                raise AppError("revision_conflict")
            previous = connection.execute("SELECT * FROM upload_chunks WHERE id=? AND start=?", (sid, start)).fetchone()
            if previous:
                if previous["end"] != end or previous["sha256"] != chunk_sha256:
                    raise AppError("idempotency_conflict")
                return self._upload_view(row)
            if row["received"] != start or row["state"] != "partial":
                raise AppError("revision_conflict", details={"reason": "noncontiguous_upload", "next_offset": row["received"]})
            # fsync precedes receipt. A crash leaves an unacknowledged tail, which
            # the next matching request truncates at the last durable offset.
            if path.exists() and path.stat().st_size < start:
                raise AppError("integrity_failed")
            with path.open("r+b" if path.exists() else "xb") as stream:
                stream.truncate(start)
                stream.seek(start)
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            sha = file_hash(path) if end == total else None
            connection.execute("INSERT INTO upload_chunks VALUES(?,?,?,?)", (sid, start, end, chunk_sha256))
            connection.execute("UPDATE transfers SET received=?,sha256=?,state=? WHERE id=?", (end, sha, "ready" if end == total else "partial", sid))
            return self._upload_view(connection.execute("SELECT * FROM transfers WHERE id=?", (sid,)).fetchone())

    @staticmethod
    def _upload_view(row):
        return {"upload_id": row["id"], "filename": row["filename"], "size": row["size"], "received_bytes": row["received"],
                "sha256": row["sha256"], "state": row["state"], "expires_at": row["expires_at"]}

    def upload(self, upload_id):
        sid = str(parse_uuid(upload_id, "upload_id"))
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT * FROM transfers WHERE id=? AND kind='upload'", (sid,)).fetchone()
        if row is None or row["expires_at"] <= self.artifacts.clock_us():
            raise AppError("not_found")
        if row["state"] != "ready":
            raise AppError("busy", details={"reason": "upload_incomplete"})
        path = self._path(sid, "upload")
        if not path.is_file() or path.stat().st_size != row["size"] or file_hash(path) != row["sha256"]:
            raise AppError("integrity_failed")
        return path

    def allocate_download(self):
        sid = str(uuid4())
        return sid, self._path(sid, "download")

    def publish_download(self, sid, *, filename):
        path = self._path(sid, "download")
        filename = self._display_name(filename)
        if not path.is_file():
            raise AppError("not_found")
        size, sha, expiry = path.stat().st_size, file_hash(path), self.artifacts.clock_us()+86400_000_000
        with opened(self.path) as connection, transaction(connection):
            connection.execute("INSERT INTO transfers VALUES(?,'download',?,?,?,?, 'ready',?)", (sid, filename, size, size, sha, expiry))
        return {"download_id": sid, "filename": filename, "size": size, "sha256": sha, "expires_at": expiry,
                "download_url": "/api/ui/downloads/"+sid}

    def download(self, download_id):
        sid = str(parse_uuid(download_id, "download_id"))
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT * FROM transfers WHERE id=? AND kind='download'", (sid,)).fetchone()
        if row is None or row["expires_at"] <= self.artifacts.clock_us():
            raise AppError("not_found")
        path = self._path(sid, "download")
        if not path.is_file() or path.stat().st_size != row["size"]:
            raise AppError("integrity_failed")
        return {"path": path, "filename": row["filename"], "size": row["size"], "sha256": row["sha256"]}

    def save_result(self, data):
        sid = str(uuid4())
        encoded = canonical(data)
        if len(encoded.encode("utf-8")) > 4*1024*1024:
            raise AppError("input_too_large")
        with opened(self.path) as connection, transaction(connection):
            connection.execute("INSERT INTO management_results VALUES(?,?,?)", (sid, encoded, self.artifacts.clock_us()+86400_000_000))
        return {"result_id": sid}

    def result(self, sid):
        sid = str(parse_uuid(sid, "result_id"))
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT * FROM management_results WHERE id=?", (sid,)).fetchone()
        if row is None or row["expires_at"] <= self.artifacts.clock_us():
            raise AppError("not_found")
        return json.loads(row["data_json"])

    def cleanup(self):
        with self._lock, opened(self.path) as connection, transaction(connection):
            for row in connection.execute("SELECT id,kind FROM transfers WHERE expires_at<=?", (self.artifacts.clock_us(),)).fetchall():
                self._path(row["id"], row["kind"]).unlink(missing_ok=True)
                connection.execute("DELETE FROM transfers WHERE id=?", (row["id"],))
            connection.execute("DELETE FROM management_results WHERE expires_at<=?", (self.artifacts.clock_us(),))
