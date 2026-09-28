"""C-01: restore failures never skip draining, and pending recovery retries."""
import asyncio
from types import SimpleNamespace

import pytest

from ccwa.app.capture import Capture
from ccwa.core.errors import AppError


def test_close_drains_every_resource_after_restore_failure():
    events = []
    subject = Capture(None, SimpleNamespace(changed=lambda: None), None)
    def failed():
        events.append("guard")
        raise AppError("config_changed")
    def sync(name):
        return SimpleNamespace(close=lambda: events.append(name))
    def async_resource(name):
        async def close():
            events.append(name)
        return SimpleNamespace(close=close)
    subject.recording = SimpleNamespace(stop=lambda: events.append("stop"))
    subject.guard = SimpleNamespace(close=failed)
    subject.forwarder = async_resource("forwarder")
    subject.workers = async_resource("workers")
    subject.jobs, subject.store, subject.artifacts = map(sync, ("jobs", "store", "artifacts"))
    with pytest.raises(AppError):
        asyncio.run(subject.close())
    assert events == ["stop", "guard", "forwarder", "workers", "jobs", "store", "artifacts"]


def test_pending_startup_restore_retries_without_detached_owner():
    async def run():
        subject = Capture(None, SimpleNamespace(changed=lambda: None), None)
        calls = []
        def restore():
            calls.append("restore")
            subject.guard.lease = None
            return {"status": "restored"}
        subject.guard_lock = asyncio.Lock()
        subject.guard = SimpleNamespace(lease={"state": "restore_pending", "control_session_id": "old"},
            release=restore, inspect_external_change=lambda: None)
        await subject.maintain()
        assert calls == ["restore"]
    asyncio.run(run())
