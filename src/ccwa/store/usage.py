# feature_ids: APP-06, NFR-07, NFR-08
"""Bounded metadata-only access records. Query values and raw URLs never enter."""
from datetime import datetime, timedelta
import json
import queue
import threading

from ccwa.store.db import opened, transaction, canonical


class UsageStore:
    def __init__(self, artifacts, *, keep_days=30, queue_size=4096):
        self.artifacts, self.path = artifacts, artifacts.root/"usage.sqlite"
        self.keep_days = keep_days
        self.queue = queue.Queue(maxsize=queue_size)
        self.stop = threading.Event()
        self.thread = None
        self.failed_count = 0
        self.dropped_count = 0
        self.pruned_day = None

    def _today(self):
        return datetime.fromtimestamp(self.artifacts.clock_us()/1_000_000).date()

    def _prune(self, connection):
        today = self._today()
        if self.pruned_day != today:
            cutoff = (today-timedelta(days=self.keep_days-1)).isoformat()
            connection.execute("DELETE FROM access_events WHERE day<?", (cutoff,))
            return today
        return self.pruned_day

    def start(self):
        with opened(self.path) as connection:
            connection.executescript("""CREATE TABLE IF NOT EXISTS access_events(
              ordinal INTEGER PRIMARY KEY,day TEXT NOT NULL,at INTEGER NOT NULL,operation_id TEXT NOT NULL,
              parameter_names TEXT NOT NULL,status INTEGER NOT NULL,response_bytes INTEGER NOT NULL,
              elapsed_ms INTEGER NOT NULL,truncated INTEGER NOT NULL,request_id TEXT NOT NULL);
              CREATE INDEX IF NOT EXISTS access_day ON access_events(day,ordinal);
            """)
            with transaction(connection):
                self.pruned_day = self._prune(connection)
        self.thread = threading.Thread(target=self._run, name="ccwa-usage", daemon=True)
        self.thread.start()
        return self

    def record(self, *, operation_id, parameter_names, status, response_bytes, elapsed_ms, truncated, request_id):
        row = (self._today().isoformat(), self.artifacts.clock_us(), operation_id,
               canonical(sorted(set(parameter_names))), status, response_bytes, elapsed_ms, int(truncated), request_id)
        try:
            self.queue.put_nowait(row)
        except queue.Full:
            self.dropped_count += 1

    def _run(self):
        while not self.stop.is_set() or not self.queue.empty():
            try:
                batch = [self.queue.get(timeout=.1)]
            except queue.Empty:
                continue
            while len(batch) < 128:
                try:
                    batch.append(self.queue.get_nowait())
                except queue.Empty:
                    break
            try:
                with opened(self.path) as connection, transaction(connection):
                    connection.executemany("INSERT INTO access_events(day,at,operation_id,parameter_names,status,response_bytes,elapsed_ms,truncated,request_id) VALUES(?,?,?,?,?,?,?,?,?)", batch)
                    pruned = self._prune(connection)
                self.pruned_day = pruned
            except Exception:
                self.failed_count += len(batch)
            finally:
                for _ in batch:
                    self.queue.task_done()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=5)
            if self.thread.is_alive():
                raise RuntimeError("Usage writer did not stop")

    def view(self, *, limit=50):
        cutoff = (self._today()-timedelta(days=self.keep_days-1)).isoformat()
        with opened(self.path, readonly=True) as connection:
            rows = [dict(row) for row in connection.execute("SELECT * FROM access_events WHERE day>=? ORDER BY ordinal DESC LIMIT ?", (cutoff, limit))]
            totals = [dict(row) for row in connection.execute("""SELECT operation_id,count(*) AS calls,
                sum(status>=400) AS errors,sum(truncated) AS truncated_responses,
                sum(response_bytes) AS response_bytes,cast(avg(elapsed_ms) AS INTEGER) AS mean_elapsed_ms
                FROM access_events WHERE day>=? GROUP BY operation_id ORDER BY calls DESC,operation_id""", (cutoff,))]
        for row in rows:
            row["parameter_names"] = json.loads(row["parameter_names"])
            row["truncated"] = bool(row["truncated"])
        return {"retention_days": self.keep_days, "operations": totals, "recent": rows,
                "health": {"failed_count": self.failed_count, "dropped_count": self.dropped_count}}

    def iter_events(self):
        """One retained read snapshot, streamed in ordinal order without a UI limit."""
        cutoff = (self._today()-timedelta(days=self.keep_days-1)).isoformat()
        with opened(self.path, readonly=True) as connection:
            cursor = connection.execute("SELECT * FROM access_events WHERE day>=? ORDER BY ordinal", (cutoff,))
            while batch := cursor.fetchmany(256):
                for item in batch:
                    row = dict(item)
                    row["parameter_names"] = json.loads(row["parameter_names"])
                    row["truncated"] = bool(row["truncated"])
                    yield row
