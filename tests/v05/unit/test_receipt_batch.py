"""Reuse a writer connection without merging receipt transactions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import sqlite3
import threading

import pytest

from ccwa.store import catalog
from ccwa.store.db import opened
from test_store_raw import begin, store


def test_one_catalog_connection_for_same_day_batch_and_visible_individual_commits(store, monkeypatch):
    connections, seen = [], []
    caller = threading.get_ident()

    @contextmanager
    def counted(path, *, readonly=False):
        with opened(path, readonly=readonly) as connection:
            if threading.get_ident() != caller and not readonly:
                connections.append(connection)
            yield connection

    original = store.catalog.confirm
    monkeypatch.setattr(catalog, "opened", counted)

    def confirm(key):
        revision = original(key)
        with opened(store.catalog.path, readonly=True) as reader:
            seen.append((revision, reader.execute("SELECT COUNT(*) FROM exchange_locations").fetchone()[0]))
        return revision

    monkeypatch.setattr(store.catalog, "confirm", confirm)
    with store._condition:
        for i in range(12):
            h = begin(store, started_utc_us=1780185599000000+i)
            assert store.offer(h, "response", b"synthetic")
            store.finish(h, status_code=200)
    assert store.flush()
    assert seen == [(n, n) for n in range(1, 13)]
    assert len(connections) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        connections[0].execute("SELECT 1")
    assert store.health()["failed_count"] == 0


def test_receipt_context_is_per_thread_and_closed_after_failure(store):
    cat = store.catalog
    with pytest.raises(RuntimeError, match="synthetic"):
        with cat.receipt_batch():
            with cat._receipt_db() as writer:
                assert not writer.in_transaction
                with ThreadPoolExecutor(1) as pool:
                    assert pool.submit(lambda: cat.revision).result() == 0
            raise RuntimeError("synthetic")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        writer.execute("SELECT 1")
    assert cat.revision == 0
