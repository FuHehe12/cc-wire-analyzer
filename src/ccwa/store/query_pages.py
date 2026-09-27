# feature_ids: APP-04, TOOL-03, TOOL-07, NFR-07
"""Bounded immutable query rows, separate from user artifacts and raw capture."""
import json
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.core.ids import parse_uuid
from ccwa.store.db import opened, transaction, canonical


class QueryPages:
    def __init__(self, artifacts, *, lifetime_us=600_000_000, maximum_bytes=256*1024*1024):
        self.artifacts, self.path = artifacts, artifacts.path
        self.lifetime_us, self.maximum_bytes = lifetime_us, maximum_bytes

    def start(self):
        with opened(self.path) as connection:
            connection.executescript("""
              CREATE TABLE IF NOT EXISTS read_views(id TEXT PRIMARY KEY,metadata_json TEXT NOT NULL,
                created_at INTEGER NOT NULL,expires_at INTEGER NOT NULL,bytes INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS read_view_rows(view_id TEXT REFERENCES read_views ON DELETE CASCADE,
                ordinal INTEGER NOT NULL,payload_json TEXT NOT NULL,PRIMARY KEY(view_id,ordinal));
            """)
        self.cleanup()
        return self

    def cleanup(self):
        with opened(self.path) as connection, transaction(connection):
            connection.execute("DELETE FROM read_views WHERE expires_at<=?", (self.artifacts.clock_us(),))

    def create(self, metadata, rows):
        stamp, sid = self.artifacts.clock_us(), str(uuid4())
        with opened(self.path) as connection, transaction(connection):
            connection.execute("DELETE FROM read_views WHERE expires_at<=?", (stamp,))
            count, used = connection.execute("SELECT count(*),COALESCE(sum(bytes),0) FROM read_views").fetchone()
            if count >= 128:
                raise AppError("busy", details={"reason": "query_snapshot_capacity"})
            encoded = canonical(metadata)
            size = len(encoded.encode("utf-8"))
            connection.execute("INSERT INTO read_views VALUES(?,?,?,?,?)", (sid, encoded, stamp, stamp+self.lifetime_us, size))
            for ordinal, row in enumerate(rows):
                value = canonical(row)
                size += len(value.encode("utf-8"))
                if size+used > self.maximum_bytes:
                    raise AppError("input_too_large", details={"reason": "query_snapshot_bytes"})
                connection.execute("INSERT INTO read_view_rows VALUES(?,?,?)", (sid, ordinal, value))
            connection.execute("UPDATE read_views SET bytes=? WHERE id=?", (size, sid))
        return sid

    def get(self, view_id):
        sid = str(parse_uuid(view_id, "snapshot_id"))
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT * FROM read_views WHERE id=?", (sid,)).fetchone()
            if row is None or row["expires_at"] <= self.artifacts.clock_us():
                raise AppError("cursor_expired")
            count = connection.execute("SELECT count(*) FROM read_view_rows WHERE view_id=?", (sid,)).fetchone()[0]
            return {"snapshot_id": sid, "created_at": row["created_at"], "expires_at": row["expires_at"], "row_count": count,
                    "metadata": json.loads(row["metadata_json"])}

    def rows(self, view_id, *, offset=0, limit=100):
        self.get(view_id)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 501:
            raise AppError("range_invalid")
        with opened(self.path, readonly=True) as connection:
            return [json.loads(row[0]) for row in connection.execute(
                "SELECT payload_json FROM read_view_rows WHERE view_id=? AND ordinal>=? ORDER BY ordinal LIMIT ?",
                (view_id, offset, limit))]
