# feature_ids: REC-06, REC-04, NFR-04
"""Persistent disposable-cache temperature; raw facts and artifacts are untouched."""
from __future__ import annotations

import json

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.store.db import opened, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache_days(source_id TEXT,day TEXT,state TEXT NOT NULL,
 last_accessed_at INTEGER NOT NULL,cold_after_ingest INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(source_id,day));
CREATE TABLE IF NOT EXISTS cache_sources(source_id TEXT PRIMARY KEY,timeline_ready INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS replaced_generations(source_id TEXT,day TEXT,generation_id TEXT,
 PRIMARY KEY(source_id,day,generation_id));
CREATE INDEX IF NOT EXISTS closed_sessions ON session_members(valid_to_catalog_revision) WHERE valid_to_catalog_revision IS NOT NULL;
CREATE INDEX IF NOT EXISTS closed_threads ON thread_members(valid_to_catalog_revision) WHERE valid_to_catalog_revision IS NOT NULL;
-- Publication and deletion only update open intervals. Historical revisions
-- can outnumber them by hundreds to one in a catalog created before upgrades.
CREATE INDEX IF NOT EXISTS active_sessions ON session_members(source_id,exchange_id,day) WHERE valid_to_catalog_revision IS NULL;
CREATE INDEX IF NOT EXISTS active_threads ON thread_members(source_id,exchange_id,day) WHERE valid_to_catalog_revision IS NULL;
"""


def touch(connection, days, stamp):
    for item in days:
        values = (stamp, item["source_id"], item["day"])
        connection.execute("UPDATE days SET last_accessed_at=? WHERE source_id=? AND day=?", values)
        connection.execute("UPDATE cache_days SET last_accessed_at=? WHERE source_id=? AND day=?", values)


def published(connection, keys, stamp, *, timeline):
    for source, day in keys:
        connection.execute("""INSERT INTO cache_days VALUES(?,?,'hot',?,0)
          ON CONFLICT(source_id,day) DO UPDATE SET state='hot',
          last_accessed_at=CASE WHEN cache_days.state='hot' THEN cache_days.last_accessed_at
          ELSE excluded.last_accessed_at END""", (source, day, stamp))
    for source in {key[0] for key in keys}:
        missing = connection.execute("""SELECT 1 FROM days d LEFT JOIN generation_roots r USING(source_id,day)
          WHERE d.source_id=? AND d.state='ready' AND r.source_id IS NULL LIMIT 1""", (source,)).fetchone()
        connection.execute("INSERT OR REPLACE INTO cache_sources VALUES(?,?)", (source, int(timeline and not missing)))


def timeline_ready(connection, sources):
    for source in sources:
        row = connection.execute("SELECT timeline_ready FROM cache_sources WHERE source_id=?", (source,)).fetchone()
        if row is not None and not row[0]:
            return False
        # A raw deletion/import can occur without a cache publication. Check the
        # published vector against the present catalog, never reopen cold files.
        if connection.execute("""SELECT 1 FROM days d LEFT JOIN generation_roots r USING(source_id,day)
          WHERE d.source_id=? AND d.state='ready' AND r.source_id IS NULL LIMIT 1""", (source,)).fetchone():
            return False
        root = connection.execute("SELECT generation_ref_json FROM generation_roots WHERE source_id=? ORDER BY day LIMIT 1", (source,)).fetchone()
        if root and connection.execute("""SELECT 1 FROM json_each(?,'$.raw_watermarks') w LEFT JOIN days d
          ON d.source_id=json_extract(w.value,'$.source_id') AND d.day=json_extract(w.value,'$.day')
          WHERE d.source_id IS NULL OR d.state!='ready' LIMIT 1""", (root[0],)).fetchone():
            return False
    return True


class CachePolicy:
    def __init__(self, derived):
        self.derived = derived

    def start(self):
        with opened(self.derived.catalog.path) as connection:
            connection.executescript(SCHEMA)
            connection.execute("""INSERT OR IGNORE INTO cache_days
              SELECT d.source_id,d.day,'hot',d.last_accessed_at,0 FROM days d
              JOIN generation_roots r USING(source_id,day)""")
            connection.commit()
        return self

    def states(self):
        with opened(self.derived.catalog.path, readonly=True) as connection:
            return {(r["source_id"], r["day"]): dict(r) for r in connection.execute("SELECT * FROM cache_days")}

    def poll_days(self):
        return self.replay_catalog()[0]

    def replay_catalog(self):
        """Never open cold raw databases. A new receipt on a cold day wakes it."""
        with opened(self.derived.catalog.path, readonly=True) as connection:
            rows = connection.execute("""SELECT d.source_id,d.day,g.source_id IS NOT NULL FROM days d
              LEFT JOIN cache_days c USING(source_id,day)
              LEFT JOIN generation_roots g USING(source_id,day) WHERE d.state='ready'
              AND (c.state IS NULL OR c.state='hot' OR (c.state='cold' AND EXISTS(
                SELECT 1 FROM ingest_receipts r WHERE r.source_id=d.source_id AND r.day=d.day
                AND r.state='ready' AND r.ingest_seq>c.cold_after_ingest))) ORDER BY d.source_id,d.day""").fetchall()
        days = [DayRef(source, day) for source, day, _ in rows]
        return days, {(source, day) for source, day, published in rows if published}

    def prune_members(self, *, batch_size=256, max_batches=16):
        """Drop closed membership intervals older than every live snapshot."""
        with opened(self.derived.catalog.path) as db:
            # One read view. A later freeze can only use the current or a newer
            # publication. A narrowed lease retains its parent's revision.
            floor = db.execute("""
                SELECT min(rev) FROM (
                  SELECT coalesce(max(catalog_revision),0) AS rev FROM timeline_publications WHERE state='ready'
                  UNION ALL
                  SELECT coalesce(cast(json_extract(context_json,'$.membership_catalog_revision') AS INTEGER),0)
                    FROM query_snapshots WHERE invalidated=0 AND expires_at>?)
                """, (self.derived.clock_us(),)).fetchone()[0]
            if not floor:
                return
            # Release the catalog writer between small batches. Session and
            # client lookup entries must disappear in the same transaction.
            for _ in range(max_batches):
                # Scanning old identities can touch the entire history of a
                # deleted day. Do so without blocking the recorder's writer.
                # Keep evidence of each former ID after a split or correction.
                threads = db.execute("""SELECT h.source_id,h.exchange_id,h.valid_from_catalog_revision,
                      h.valid_to_catalog_revision,h.thread_id,h.day
                    FROM thread_members h WHERE h.valid_to_catalog_revision<=?
                      AND EXISTS(SELECT 1 FROM thread_members n
                        WHERE n.source_id=h.source_id AND n.exchange_id=h.exchange_id
                          AND n.valid_from_catalog_revision>h.valid_from_catalog_revision
                          AND n.valid_from_catalog_revision<=? AND n.day=h.day AND n.thread_id=h.thread_id)
                    ORDER BY h.valid_to_catalog_revision LIMIT ?""", (floor, floor, batch_size)).fetchall()
                if not threads and not db.execute("SELECT 1 FROM session_members WHERE valid_to_catalog_revision<=? LIMIT 1",
                                                 (floor,)).fetchone():
                    break
                with transaction(db):
                    removed = db.execute("""DELETE FROM session_members WHERE rowid IN (
                        SELECT rowid FROM session_members WHERE valid_to_catalog_revision<=?
                        ORDER BY valid_to_catalog_revision LIMIT ?)
                        RETURNING source_id,exchange_id,valid_from_catalog_revision""",
                        (floor, batch_size)).fetchall()
                    db.executemany("""DELETE FROM client_session_members
                        WHERE source_id=? AND exchange_id=? AND revision=?""", removed)
                    db.executemany("""DELETE FROM thread_members
                        WHERE source_id=? AND exchange_id=? AND valid_from_catalog_revision=?
                          AND valid_to_catalog_revision=? AND thread_id=? AND day=?""", threads)
                if max(len(removed), len(threads)) < batch_size:
                    break

    def reclaim_replaced(self, raw):
        """Caller holds the publication lock. Never infer ownership from age."""
        with opened(self.derived.catalog.path, readonly=True) as catalog:
            # A new freeze can only acquire the active generation. Narrowing a
            # snapshot preserves the original lease, including its expiry.
            row = catalog.execute("""SELECT r.source_id,r.day,r.generation_id
                FROM replaced_generations r JOIN generation_roots g USING(source_id,day)
                JOIN cache_days c USING(source_id,day) JOIN days d USING(source_id,day)
                WHERE c.state='hot' AND d.state='ready'
                  AND json_extract(g.generation_ref_json,'$.generation_id')<>r.generation_id
                  AND NOT EXISTS(
                    SELECT 1 FROM query_snapshots q, json_each(q.context_json,'$.cache_generation') x
                    WHERE q.invalidated=0 AND q.expires_at>?
                      AND json_extract(x.value,'$.source_id')=r.source_id AND json_extract(x.value,'$.day')=r.day
                      AND json_extract(x.value,'$.generation_ref.generation_id')=r.generation_id)
                ORDER BY r.rowid LIMIT 1""", (self.derived.clock_us(),)).fetchone()
        if not row:
            return
        try:
            self.derived.retire_generation(DayRef(row[0], row[1]), row[2], raw=raw)
        except AppError as error:
            if error.code in {"not_found", "busy", "day_busy"}:
                return
            raise
        # A crash after the derived commit can repeat the empty deletion.
        with opened(self.derived.catalog.path) as db, transaction(db):
            db.execute("DELETE FROM replaced_generations WHERE source_id=? AND day=? AND generation_id=?", tuple(row))

    def candidates(self, keep_days, *, limit=32, after=None):
        if type(keep_days) is not int or keep_days < 0:
            raise AppError("bad_parameter", details={"field": "cache_days"})
        if keep_days == 0:
            return []
        cutoff = self.derived.clock_us()-keep_days*86_400_000_000
        with opened(self.derived.catalog.path, readonly=True) as connection:
            rows = connection.execute("""SELECT c.source_id,c.day FROM cache_days c JOIN days d USING(source_id,day)
              WHERE d.state='ready' AND c.state='hot' AND c.last_accessed_at<?
              AND (c.last_accessed_at,c.source_id,c.day)>(?,?,?)
              ORDER BY c.last_accessed_at,c.source_id,c.day LIMIT ?""", (cutoff, *(after or (-1, "", "")), limit)).fetchall()
        return [DayRef(*row) for row in rows]

    def _finish(self, day):
        path = self.derived._path(day)
        # Only the known disposable SQLite and its sidecars, never a directory.
        try:
            for item in (path, path.with_name(path.name+"-wal"), path.with_name(path.name+"-shm")):
                item.unlink(missing_ok=True)
        except OSError:
            raise AppError("file_in_use", retryable=True) from None
        with opened(self.derived.catalog.path) as connection, transaction(connection):
            connection.execute("UPDATE cache_days SET state='cold' WHERE source_id=? AND day=?",
                               (str(day.source_id), day.day.isoformat()))

    def evict(self, raw, day, *, keep_days=None, fault=None):
        """Caller holds the replay publication lock; intent is durable before unlink."""
        source, date = str(day.source_id), day.day.isoformat()
        with raw.maintenance_guard([day]):
            with opened(self.derived.catalog.path) as connection, transaction(connection):
                current = connection.execute("SELECT * FROM cache_days WHERE source_id=? AND day=?", (source, date)).fetchone()
                if current is None or current["state"] == "cold":
                    return False
                if current["state"] == "hot" and keep_days is not None:
                    if keep_days == 0 or current["last_accessed_at"] >= self.derived.clock_us()-keep_days*86_400_000_000:
                        return False
                for row in connection.execute("SELECT context_json FROM query_snapshots WHERE invalidated=0 AND expires_at>?", (self.derived.clock_us(),)):
                    if any(x["source_id"] == source and x["day"] == date for x in json.loads(row[0])["resolved_days"]):
                        raise AppError("day_busy", details={"reason": "snapshot_lease"})
                maximum = current["cold_after_ingest"] if current["state"] == "evicting" else connection.execute(
                    "SELECT COALESCE(MAX(ingest_seq),0) FROM ingest_receipts").fetchone()[0]
                connection.execute("UPDATE cache_days SET state='evicting',cold_after_ingest=? WHERE source_id=? AND day=?", (maximum, source, date))
                connection.execute("DELETE FROM generation_roots WHERE source_id=? AND day=?", (source, date))
                connection.execute("INSERT OR REPLACE INTO cache_sources VALUES(?,0)", (source,))
                self.derived.catalog.bump(connection)
            if fault:
                fault("prepared")
            self._finish(day)
        return True

    def recover(self, raw):
        # Raw retention owns removing days. Its completed deletion must not leave
        # an old disposable-cache intent blocking every future replay cycle.
        with opened(self.derived.catalog.path) as connection, transaction(connection):
            connection.execute("""DELETE FROM replaced_generations WHERE NOT EXISTS(SELECT 1 FROM generation_roots g
              WHERE g.source_id=replaced_generations.source_id AND g.day=replaced_generations.day)""")
            connection.execute("""DELETE FROM cache_days WHERE NOT EXISTS(SELECT 1 FROM days d
              WHERE d.source_id=cache_days.source_id AND d.day=cache_days.day)""")
        ready = {(r["source_id"], r["day"]) for r in raw.get_days() if r["state"] == "ready"}
        for (source, date), row in self.states().items():
            if row["state"] == "evicting" and (source, date) in ready:
                self.evict(raw, DayRef(source, date))

    def timeline_ready(self, sources):
        with opened(self.derived.catalog.path, readonly=True) as connection:
            return timeline_ready(connection, sources)
