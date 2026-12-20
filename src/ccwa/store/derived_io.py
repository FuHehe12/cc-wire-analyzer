# feature_ids: PRO-02, REC-04, NFR-04
"""Bounded, thread-local cache IO scopes; never change raw durability settings."""
from collections import OrderedDict
from contextlib import contextmanager

from ccwa.core.errors import AppError, bad_parameter
from ccwa.store.db import connect, transaction
from ccwa.store.content import write_content, publish_content_refs


class ReadSession:
    def __init__(self, store, maximum=8):
        self.store, self.maximum = store, maximum
        self.connections = OrderedDict()
        # A verified revision may also have a known set of enabled capabilities.
        self.validated = {}

    def connection(self, day):
        if day in self.connections:
            self.connections.move_to_end(day)
            return self.connections[day]
        if len(self.connections) == self.maximum:
            old_day, old = self.connections.popitem(last=False)
            old.close()
            self.validated = {k: v for k, v in self.validated.items() if k[0] != old_day}
        connection = open_reader(self.store, day)
        self.connections[day] = connection
        return connection

    def close(self):
        for connection in self.connections.values():
            connection.close()
        self.connections.clear()
        self.validated.clear()


@contextmanager
def read_session(store):
    current = getattr(store._io, "reader", None)
    if current is not None:
        yield current
        return
    session = ReadSession(store)
    store._io.reader = session
    try:
        yield session
    finally:
        store._io.reader = None
        session.close()


@contextmanager
def read_connection(store, day):
    session = getattr(store._io, "reader", None)
    if session is not None:
        yield session.connection(day)
    else:
        connection = open_reader(store, day)
        try:
            yield connection
        finally:
            connection.close()


def open_reader(store, day):
    path = store._path(day)
    if not path.exists():
        raise AppError("source_unavailable", details={"reason": "derived_missing"})
    return connect(path, readonly=True)


class ContentBatch:
    def __init__(self, connection, generation):
        self.connection, self.generation = connection, generation

    def put(self, ref, chunks):
        self.connection.execute("SAVEPOINT content_value")
        try:
            value = write_content(self.connection, self.generation, ref, chunks)
        except BaseException:
            self.connection.execute("ROLLBACK TO content_value")
            self.connection.execute("RELEASE content_value")
            raise
        self.connection.execute("RELEASE content_value")
        return value


@contextmanager
def content_batch(store, day, generation):
    connection = connect(store._path(day))
    try:
        with transaction(connection):
            yield ContentBatch(connection, generation)
    finally:
        connection.close()


def replace_timeline(connection, generation, revision):
    """Keep matching intervals open, without letting an omitted prior row hide a gap."""
    missing = connection.execute("""SELECT entity_id FROM entities
        WHERE generation_id=? AND kind='protocol' AND valid_to_revision IS NULL
        EXCEPT SELECT entity_id FROM initial_timeline LIMIT 1""", (generation,)).fetchone()
    if missing:
        raise AppError("integrity_failed", details={"reason": "incomplete_timeline"})
    connection.execute("""DELETE FROM initial_timeline AS t WHERE EXISTS (
        SELECT 1 FROM entities e WHERE e.generation_id=? AND e.kind='timeline'
        AND e.entity_id=t.entity_id AND e.valid_to_revision IS NULL
        AND e.payload_json IS t.payload AND e.payload_codec IS t.codec AND e.compact_json IS t.compact)""",
        (generation,))
    connection.execute("""UPDATE entities SET valid_to_revision=? WHERE generation_id=? AND kind='timeline'
        AND valid_to_revision IS NULL AND entity_id IN (SELECT entity_id FROM initial_timeline)""",
        (revision, generation))


@contextmanager
def revision_writer(connection, generation, revision, staged):
    """Encode private batches in a connection-local temp table before taking the write lock."""
    if staged is not None:
        connection.execute("PRAGMA temp_store=FILE")
        connection.execute("""CREATE TEMP TABLE initial_timeline(
            entity_id TEXT PRIMARY KEY,payload,codec TEXT,compact TEXT)""")
        for prepared, payloads in staged:
            if any(kind != "timeline" for kind, *_ in prepared):
                raise bad_parameter("entities", "expected_timeline")
            publish_content_refs(connection, generation, revision, payloads, verify_only=True)
            with connection:
                connection.executemany("INSERT INTO initial_timeline VALUES(?,?,?,?)",
                    (item[1:] for item in prepared))
    with transaction(connection):
        yield
