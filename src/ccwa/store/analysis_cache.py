# feature_ids: TOOL-03, TOOL-04, TOOL-05, TOOL-07, APP-04
"""Disposable analysis state and ordered rows; user artifacts are never changed."""
import json
from contextlib import contextmanager
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.store.db import opened, transaction, canonical


class AnalysisCache:
    def __init__(self, artifacts):
        self.artifacts = artifacts
        self.path = artifacts.path.with_name("analysis.sqlite")

    def start(self):
        with opened(self.path) as connection:
            connection.executescript("""
              CREATE TABLE IF NOT EXISTS analysis_meta(version INTEGER NOT NULL);
              INSERT INTO analysis_meta SELECT 1 WHERE NOT EXISTS(SELECT 1 FROM analysis_meta);
              CREATE TABLE IF NOT EXISTS analysis_runs(id TEXT PRIMARY KEY,options TEXT NOT NULL,
                state TEXT NOT NULL,expires_at INTEGER NOT NULL,done INTEGER NOT NULL DEFAULT 0);
              CREATE TABLE IF NOT EXISTS analysis_rows(run_id TEXT REFERENCES analysis_runs ON DELETE CASCADE,
                series TEXT NOT NULL,key TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(run_id,series,key));
              CREATE TABLE IF NOT EXISTS analysis_text(run_id TEXT REFERENCES analysis_runs ON DELETE CASCADE,
                side TEXT NOT NULL,offset INTEGER NOT NULL,text TEXT NOT NULL,PRIMARY KEY(run_id,side,offset));
            """)
            if connection.execute("SELECT version FROM analysis_meta").fetchone()[0] != 1:
                raise AppError("source_unavailable", details={"reason": "analysis_schema"})
        self.cleanup()
        return self

    def cleanup(self):
        with opened(self.path) as connection, transaction(connection):
            connection.execute("DELETE FROM analysis_runs WHERE expires_at<=?", (self.artifacts.clock_us(),))

    def create(self, options, state, expires_at):
        key = str(uuid4())
        with opened(self.path) as connection, transaction(connection):
            connection.execute("DELETE FROM analysis_runs WHERE expires_at<=?", (self.artifacts.clock_us(),))
            connection.execute("INSERT INTO analysis_runs VALUES(?,?,?,?,0)", (key, canonical(options), canonical(state), expires_at))
        return key

    def get(self, run):
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT * FROM analysis_runs WHERE id=?", (run,)).fetchone()
            if row is None or row["expires_at"] <= self.artifacts.clock_us():
                raise AppError("cursor_expired")
            return {"id": run, "options": json.loads(row["options"]), "state": json.loads(row["state"]),
                    "expires_at": row["expires_at"], "done": bool(row["done"])}

    @contextmanager
    def batch(self, run):
        self.get(run)
        with opened(self.path) as connection, transaction(connection):
            yield AnalysisBatch(connection, run)

    def rows(self, run, series, *, after="", limit=100):
        self.get(run)
        if not 1 <= limit <= 501:
            raise AppError("range_invalid")
        with opened(self.path, readonly=True) as connection:
            return [{"key": row[0], "data": json.loads(row[1])} for row in connection.execute(
                "SELECT key,payload FROM analysis_rows WHERE run_id=? AND series=? AND key>? ORDER BY key LIMIT ?",
                (run, series, after, limit))]

    def value(self, run, series, key):
        self.get(run)
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT payload FROM analysis_rows WHERE run_id=? AND series=? AND key=?", (run, series, key)).fetchone()
        return json.loads(row[0]) if row else None

    def count(self, run, series):
        with opened(self.path, readonly=True) as connection:
            return connection.execute("SELECT count(*) FROM analysis_rows WHERE run_id=? AND series=?", (run, series)).fetchone()[0]

    def texts(self, run, side, *, offset=0, length=4096):
        if offset < 0 or not 0 <= length <= 65536:
            raise AppError("range_invalid")
        with opened(self.path, readonly=True) as connection:
            # The start predecessor is indexed; no scan of preceding long text.
            anchor = connection.execute("SELECT max(offset) FROM analysis_text WHERE run_id=? AND side=? AND offset<=?", (run, side, offset)).fetchone()[0]
            if anchor is None:
                return ""
            pieces = []
            for row in connection.execute("SELECT offset,text FROM analysis_text WHERE run_id=? AND side=? AND offset>=? AND offset<? ORDER BY offset",
                    (run, side, anchor, offset+length)):
                pieces.append(row[1][max(0, offset-row[0]):max(0, offset+length-row[0])])
            return "".join(pieces)

    def text_chunks(self, run, side, *, start=0):
        after = start-1
        while True:
            with opened(self.path, readonly=True) as connection:
                rows = connection.execute("SELECT offset,text FROM analysis_text WHERE run_id=? AND side=? AND offset>? ORDER BY offset LIMIT 16",
                                          (run, side, after)).fetchall()
            if not rows:
                return
            for row in rows:
                yield row[1]
            after = rows[-1][0]


class AnalysisBatch:
    def __init__(self, connection, run):
        self.connection, self.run = connection, run

    def get(self, series, key):
        row = self.connection.execute("SELECT payload FROM analysis_rows WHERE run_id=? AND series=? AND key=?", (self.run, series, key)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, series, key, value):
        self.connection.execute("INSERT INTO analysis_rows VALUES(?,?,?,?) ON CONFLICT(run_id,series,key) DO UPDATE SET payload=excluded.payload",
                                (self.run, series, key, canonical(value)))

    def unique(self, series, key, value):
        return self.connection.execute("INSERT OR IGNORE INTO analysis_rows VALUES(?,?,?,?)", (self.run, series, key, canonical(value))).rowcount == 1

    def save(self, state, *, done=False):
        self.connection.execute("UPDATE analysis_runs SET state=?,done=? WHERE id=?", (canonical(state), int(done), self.run))

    def text(self, side, offset, text):
        self.connection.execute("INSERT OR REPLACE INTO analysis_text VALUES(?,?,?,?)", (self.run, side, offset, text))

    def clear(self, series):
        self.connection.execute("DELETE FROM analysis_rows WHERE run_id=? AND series=?", (self.run, series))

    def clear_text(self, side):
        self.connection.execute("DELETE FROM analysis_text WHERE run_id=? AND side=?", (self.run, side))
