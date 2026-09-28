# feature_ids: TOOL-03, TOOL-04, TOOL-05, TOOL-07, APP-04
"""Disposable analysis state and ordered rows; user artifacts are never changed."""
import json
from contextlib import contextmanager
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.core.ids import parse_uuid
from ccwa.store.db import opened, transaction, canonical

SCHEMA = """
 CREATE TABLE IF NOT EXISTS analysis_meta(version INTEGER NOT NULL);
 INSERT INTO analysis_meta SELECT 2 WHERE NOT EXISTS(SELECT 1 FROM analysis_meta);
 CREATE TABLE IF NOT EXISTS analysis_runs(id TEXT PRIMARY KEY,options TEXT NOT NULL,
   state TEXT NOT NULL,expires_at INTEGER NOT NULL,done INTEGER NOT NULL DEFAULT 0);
 CREATE TABLE IF NOT EXISTS analysis_rows(run_id TEXT REFERENCES analysis_runs ON DELETE CASCADE,
   series TEXT NOT NULL,key TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(run_id,series,key));
 CREATE TABLE IF NOT EXISTS analysis_text(run_id TEXT REFERENCES analysis_runs ON DELETE CASCADE,
   side TEXT NOT NULL,offset INTEGER NOT NULL,text TEXT NOT NULL,PRIMARY KEY(run_id,side,offset));
"""

class AnalysisCache:
    def __init__(self, artifacts):
        self.artifacts = artifacts
        self.path = artifacts.path.with_name("analysis.sqlite")

    def start(self):
        with opened(self.path) as connection:
            connection.executescript(SCHEMA)
            version = connection.execute("SELECT version FROM analysis_meta").fetchone()[0]
            if version == 1:
                # v1 held disposable results in this file. Existing query links
                # expire; durable prompts, annotations and jobs live elsewhere.
                with transaction(connection):
                    connection.execute("DELETE FROM analysis_runs")
                    connection.execute("UPDATE analysis_meta SET version=2")
            elif version != 2:
                raise AppError("source_unavailable", details={"reason": "analysis_schema"})
        self.cleanup()
        return self

    def cleanup(self):
        with opened(self.path, readonly=True) as connection:
            expired = [row[0] for row in connection.execute("SELECT id FROM analysis_runs WHERE expires_at<=? LIMIT 32", (self.artifacts.clock_us(),))]
        for run in expired:
            target = self.run_path(run)
            try:
                target.unlink(missing_ok=True)
                for suffix in ("-wal", "-shm"):
                    target.with_name(target.name+suffix).unlink(missing_ok=True)
            except PermissionError:
                # Windows may still hold an expiring reader; retain the manifest
                # entry so the next explicit cleanup retries this exact file.
                continue
            with opened(self.path) as connection, transaction(connection):
                connection.execute("DELETE FROM analysis_runs WHERE id=?", (run,))

    def run_path(self, run):
        identity = str(parse_uuid(run, "analysis_run"))
        return self.path.with_name("analysis."+identity+".sqlite")

    def create(self, options, state, expires_at):
        self.cleanup()
        key = str(uuid4())
        values = (key, canonical(options), canonical(state), expires_at)
        # Independent jobs never compete for a large result transaction. The
        # manifest contains only small admission/expiry metadata.
        with opened(self.path) as connection, transaction(connection):
            connection.execute("INSERT INTO analysis_runs VALUES(?,?,?,?,0)", values)
        with opened(self.run_path(key)) as connection:
            connection.executescript(SCHEMA)
            with transaction(connection):
                connection.execute("INSERT INTO analysis_runs VALUES(?,?,?,?,0)", values)
        return key

    def get(self, run):
        target = self.run_path(run)
        if not target.exists():
            raise AppError("cursor_expired")
        with opened(target, readonly=True) as connection:
            if connection.execute("SELECT version FROM analysis_meta").fetchone()[0] != 2:
                raise AppError("source_unavailable", details={"reason": "analysis_schema"})
            row = connection.execute("SELECT * FROM analysis_runs WHERE id=?", (run,)).fetchone()
            if row is None or row["expires_at"] <= self.artifacts.clock_us():
                raise AppError("cursor_expired")
            return {"id": run, "options": json.loads(row["options"]), "state": json.loads(row["state"]),
                    "expires_at": row["expires_at"], "done": bool(row["done"])}

    def completed(self, options):
        with opened(self.path, readonly=True) as connection:
            ids = [row[0] for row in connection.execute(
                "SELECT id FROM analysis_runs WHERE options=? AND expires_at>? ORDER BY rowid DESC LIMIT 32",
                (canonical(options), self.artifacts.clock_us()))]
        for run in ids:
            try:
                if self.get(run)["done"]:
                    return run
            except AppError as error:
                if error.code != "cursor_expired":
                    raise
        return None

    @contextmanager
    def batch(self, run):
        with self.writer(run) as writer, writer.batch() as batch:
            yield batch

    @contextmanager
    def writer(self, run):
        self.get(run)
        with opened(self.run_path(run)) as connection:
            # Disposable derived results: WAL commits remain atomic after a
            # process exit; power-loss recovery may recompute the last batch.
            # Raw facts and durable jobs/artifacts keep their FULL durability.
            connection.execute("PRAGMA synchronous=NORMAL")
            yield AnalysisWriter(connection, run)

    def rows(self, run, series, *, after="", limit=100):
        self.get(run)
        if not 1 <= limit <= 501:
            raise AppError("range_invalid")
        with opened(self.run_path(run), readonly=True) as connection:
            return [{"key": row[0], "data": json.loads(row[1])} for row in connection.execute(
                "SELECT key,payload FROM analysis_rows WHERE run_id=? AND series=? AND key>? ORDER BY key LIMIT ?",
                (run, series, after, limit))]

    def value(self, run, series, key):
        self.get(run)
        with opened(self.run_path(run), readonly=True) as connection:
            row = connection.execute("SELECT payload FROM analysis_rows WHERE run_id=? AND series=? AND key=?", (run, series, key)).fetchone()
        return json.loads(row[0]) if row else None

    def count(self, run, series):
        if not self.run_path(run).exists():
            return 0
        with opened(self.run_path(run), readonly=True) as connection:
            return connection.execute("SELECT count(*) FROM analysis_rows WHERE run_id=? AND series=?", (run, series)).fetchone()[0]

    def texts(self, run, side, *, offset=0, length=4096):
        if offset < 0 or not 0 <= length <= 65536:
            raise AppError("range_invalid")
        with opened(self.run_path(run), readonly=True) as connection:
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
            with opened(self.run_path(run), readonly=True) as connection:
                rows = connection.execute("SELECT offset,text FROM analysis_text WHERE run_id=? AND side=? AND offset>? ORDER BY offset LIMIT 16",
                                          (run, side, after)).fetchall()
            if not rows:
                return
            for row in rows:
                yield row[1]
            after = rows[-1][0]


class AnalysisWriter:
    """Keep WAL open between atomic units; independent runs use different files."""
    def __init__(self, connection, run):
        self.connection, self.run = connection, run

    @contextmanager
    def batch(self):
        with transaction(self.connection):
            yield AnalysisBatch(self.connection, self.run)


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

    def texts(self, side, offset, length):
        anchor = self.connection.execute("SELECT max(offset) FROM analysis_text WHERE run_id=? AND side=? AND offset<=?",
                                         (self.run, side, offset)).fetchone()[0]
        if anchor is None:
            return ""
        return "".join(row[1][max(0, offset-row[0]):max(0, offset+length-row[0])] for row in self.connection.execute(
            "SELECT offset,text FROM analysis_text WHERE run_id=? AND side=? AND offset>=? AND offset<? ORDER BY offset",
            (self.run, side, anchor, offset+length)))
