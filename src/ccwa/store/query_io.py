# feature_ids: APP-04, NFR-04, NFR-11
"""Reuse checkpoint handles within one synchronous query, never its transactions."""
from contextlib import ExitStack, contextmanager, nullcontext
from threading import local

from ccwa.store.db import opened


_worker = local()


@contextmanager
def query_checkpoints():
    # Closing the last SQLite handle after each progress update can repeatedly
    # checkpoint and recreate the WAL. Keep handles only until this job returns.
    previous = getattr(_worker, "session", None)
    with ExitStack() as stack:
        _worker.session = stack, {}
        try:
            yield
        finally:
            _worker.session = previous


def checkpoint_connection(path, *, readonly=False):
    session = getattr(_worker, "session", None)
    if session is None:
        return opened(path, readonly=readonly)
    stack, handles = session
    key = path, readonly
    if key not in handles:
        handles[key] = stack.enter_context(opened(path, readonly=readonly))
    connection = handles[key]
    if connection.in_transaction:
        # A nested call must not observe or commit the outer transaction.
        return opened(path, readonly=readonly)
    return nullcontext(connection)
