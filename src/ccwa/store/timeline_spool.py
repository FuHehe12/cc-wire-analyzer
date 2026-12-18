# feature_ids: SEQ-01, SEQ-02, REC-06
"""Private, disposable SQLite work tables. Memory is bounded by one row.

The caller supplies a DTO codec; storage never imports a domain algorithm.
All work is untrusted cache data, never executable Python serialization.
"""
import json
import os
import sqlite3
import threading
import hashlib
import re
import zlib
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


def key(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class TimelineSpool:
    def __init__(self, parent, encode, decode, *, checkpoint=lambda: None, identity=None):
        self.parent, self.encode, self.decode = Path(parent), encode, decode
        self.checkpoint = checkpoint
        self.connection = None
        self.ticks = 0
        self.identity = identity
        self.complete = False
        sources = sorted({row["source_id"] for row in identity.get("roots", ())}) if isinstance(identity, dict) else []
        self.owner = hashlib.sha256(key(sources).encode()).hexdigest()

    def __enter__(self):
        self.parent.mkdir(parents=True, exist_ok=True)
        self.directory = None if self.identity else TemporaryDirectory(prefix=f"timeline-{os.getpid()}-{threading.get_ident()}-", dir=self.parent)
        self.path = self.parent/(self.owner+"-"+hashlib.sha256(key(self.identity).encode()).hexdigest()+".sqlite") if self.identity else Path(self.directory.name)/"work.sqlite"
        self.connection = sqlite3.connect(self.path)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=NORMAL")
        version = self.connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2):
            self.connection.close()
            raise ValueError("unknown timeline work schema")
        self.connection.executescript("""
          PRAGMA temp_store=FILE;
          PRAGMA cache_size=-2048;
          CREATE TABLE IF NOT EXISTS objects(bucket TEXT,key TEXT,value TEXT,PRIMARY KEY(bucket,key));
          CREATE TABLE IF NOT EXISTS links(bucket TEXT,group_key TEXT,member TEXT,value TEXT,ordinal INTEGER,
            PRIMARY KEY(bucket,group_key,member));
          CREATE INDEX IF NOT EXISTS linked ON links(bucket,group_key,ordinal,member);
          CREATE TABLE IF NOT EXISTS steps(id TEXT PRIMARY KEY,wall INTEGER,run TEXT,mono INTEGER,value TEXT);
          CREATE INDEX IF NOT EXISTS ordered_steps ON steps(wall,run,mono,id);
          CREATE TABLE IF NOT EXISTS stack(bucket TEXT,seq INTEGER PRIMARY KEY AUTOINCREMENT,value TEXT);
          PRAGMA user_version=2;
        """)
        return self

    def __exit__(self, *exc):
        self.connection.rollback()
        self.connection.close()
        if self.directory:
            self.directory.cleanup()
        elif self.complete:
            # The single publication scheduler also owns this source's obsolete
            # checkpoints. A successful replacement makes them disposable; a
            # failed replacement keeps the previous resumable phase database.
            for path in self.parent.glob(self.owner+"-*.sqlite"):
                if re.fullmatch(r"[0-9a-f]{64}-[0-9a-f]{64}\.sqlite", path.name):
                    for suffix in ("", "-wal", "-shm"):
                        try:
                            path.with_name(path.name+suffix).unlink(missing_ok=True)
                        except OSError:
                            # A scanner may transiently hold it on Windows.
                            # Retry on the next successful source publication.
                            break

    def phase(self, name, action):
        saved = self.get("phases", name)
        if saved is not None:
            return saved["result"]
        self.checkpoint()
        try:
            result = action()
            self.put("phases", name, {"result": result})
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise
        return result

    def pulse(self):
        self.ticks += 1
        if self.ticks % 64 == 0:
            self.checkpoint()

    def pack(self, value):
        text = key(self.encode(value))
        if len(text) < 1024:
            return text
        raw = text.encode("utf-8")
        packed = b"CCWAZ1"+zlib.compress(raw, 3)
        return packed if len(packed) < len(raw) else text

    def unpack(self, value):
        if isinstance(value, bytes):
            if not value.startswith(b"CCWAZ1"):
                raise ValueError("unknown timeline work encoding")
            value = zlib.decompress(value[6:])
        return self.decode(json.loads(value))

    def put(self, bucket, name, value):
        self.pulse()
        self.connection.execute("INSERT OR REPLACE INTO objects VALUES(?,?,?)", (bucket, key(name), self.pack(value)))

    def get(self, bucket, name, default=None):
        self.pulse()
        row = self.connection.execute("SELECT value FROM objects WHERE bucket=? AND key=?", (bucket, key(name))).fetchone()
        return self.unpack(row[0]) if row else default

    def has(self, bucket, name):
        return self.connection.execute("SELECT 1 FROM objects WHERE bucket=? AND key=?", (bucket, key(name))).fetchone() is not None

    def items(self, bucket):
        rows = self.connection.execute("SELECT key,value FROM objects WHERE bucket=? ORDER BY key", (bucket,))
        for name, value in rows:
            self.pulse()
            yield json.loads(name), self.unpack(value)

    def values(self, bucket):
        for _, value in self.items(bucket):
            yield value

    def link(self, bucket, group, member, value, ordinal=0):
        self.pulse()
        self.connection.execute("INSERT OR REPLACE INTO links VALUES(?,?,?,?,?)",
            (bucket, key(group), key(member), self.pack(value), ordinal))

    def linked(self, bucket, group, *, reverse=False, before=None):
        direction = "DESC" if reverse else "ASC"
        boundary = " AND ordinal<?" if before is not None else ""
        params = (bucket, key(group)) if before is None else (bucket, key(group), before)
        rows = self.connection.execute(f"SELECT value FROM links WHERE bucket=? AND group_key=?{boundary} "
            f"ORDER BY ordinal {direction},member {direction}", params)
        for row in rows:
            self.pulse()
            yield self.unpack(row[0])

    def count(self, bucket, group=None):
        if group is None:
            return self.connection.execute("SELECT COUNT(*) FROM objects WHERE bucket=?", (bucket,)).fetchone()[0]
        return self.connection.execute("SELECT COUNT(*) FROM links WHERE bucket=? AND group_key=?", (bucket, key(group))).fetchone()[0]

    def add_step(self, step):
        self.pulse()
        self.connection.execute("INSERT INTO steps VALUES(?,?,?,?,?)", (step.step_id, *step.order()[:3], self.pack(step)))

    def step(self, sid):
        self.pulse()
        row = self.connection.execute("SELECT value FROM steps WHERE id=?", (sid,)).fetchone()
        return self.unpack(row[0]) if row else None

    def steps(self):
        for row in self.connection.execute("SELECT value FROM steps ORDER BY wall,run,mono,id"):
            self.pulse()
            yield self.unpack(row[0])

    def push(self, bucket, value):
        self.connection.execute("INSERT INTO stack(bucket,value) VALUES(?,?)", (bucket, self.pack(value)))

    def pop(self, bucket):
        self.pulse()
        row = self.connection.execute("SELECT seq,value FROM stack WHERE bucket=? ORDER BY seq DESC LIMIT 1", (bucket,)).fetchone()
        if row is None:
            return None
        self.connection.execute("DELETE FROM stack WHERE seq=?", (row[0],))
        return self.unpack(row[1])


@contextmanager
def timeline_spool(derived, encode, decode, checkpoint, identity=None):
    with TimelineSpool(derived.catalog.path.parent/".timeline-work", encode, decode, checkpoint=checkpoint, identity=identity) as spool:
        yield spool
