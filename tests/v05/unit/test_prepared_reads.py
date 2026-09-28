"""Single-call preparation keeps the frozen cursor and yields to other work."""
import asyncio
import time
from types import SimpleNamespace
from ccwa.query.prepared_reads import execute_prepared


def test_preparation_returns_only_the_original_frozen_continuation():
    calls, ticks = [], []
    pending = {"data": {"job": {"job_id": "j"}}, "next": {"page": "/api/sessions?cursor=pinned"}}
    complete = {"data": {"items": ["original snapshot"]}}
    def read(op, args):
        calls.append((op, args))
        time.sleep(.03)
        return complete if args.get("cursor") else pending
    async def scenario():
        task = asyncio.create_task(execute_prepared(read, "sessions.get", {"q": "original", "_context": {"path": {"id": "s"}}},
            SimpleNamespace(get=lambda key: {"state": "succeeded"})))
        while not task.done():
            ticks.append(1)
            await asyncio.sleep(.005)
        return await task
    assert asyncio.run(scenario()) == complete
    assert len(ticks) >= 3
    assert calls[-1] == ("sessions.get", {"cursor": "pinned", "_context": {"path": {"id": "s"}}})


def test_pending_deadline_does_not_create_another_query():
    calls = []
    pending = {"data": {"job": {"job_id": "j"}}, "next": {"page": "/api/sessions?cursor=pinned"}}
    def read(op, args):
        calls.append(args)
        return pending
    result = asyncio.run(execute_prepared(read, "sessions.list", {},
        SimpleNamespace(get=lambda key: {"state": "running"}), timeout=.001))
    assert result is pending and calls == [{}]
