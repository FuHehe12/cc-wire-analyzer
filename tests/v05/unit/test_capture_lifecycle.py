"""C-01: restore failures never skip draining, and pending recovery retries."""
import asyncio
from types import SimpleNamespace

import pytest

from ccwa.app.capture import Capture
from ccwa.core.errors import AppError


def test_first_idle_maintenance_preserves_the_confirmed_runtime_revision(isolated_env, monkeypatch):
    from ccwa.app.config import load_config
    from ccwa.app.files import current_user_sid
    from ccwa.app.resources import load_resources
    from ccwa.app.runtime import Runtime

    async def run():
        root = isolated_env.root
        config = load_config(isolated_env.env, user_home=root/"user", temp_home=root.parent,
                             test_mode=True, test_root=str(root))
        runtime = Runtime("fixture", load_resources(root/"_version.py"), config.mode, None)
        runtime.port = 5123
        subject = Capture(config, runtime, current_user_sid())
        try:
            await subject.start()
            confirmed = runtime.revision
            await subject.maintain()
            subject.recording.check_revision(confirmed)
            health = subject.store.health()
            monkeypatch.setattr(subject.store, "health", lambda: health | {"failed_count": 1})
            await subject.maintain()
            with pytest.raises(AppError) as stale:
                subject.recording.check_revision(confirmed)
            assert stale.value.code == "revision_conflict"
            await subject.maintain()
            assert runtime.revision == confirmed + 1
        finally:
            await subject.close()

    asyncio.run(run())


@pytest.mark.parametrize("command", ["stop_service", "prepare_update"])
@pytest.mark.parametrize("changed", [False, True])
def test_idle_command_during_maintenance_rechecks_the_confirmation(tmp_path, command, changed):
    from ccwa.app.services import Services

    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        transitions = []
        config = SimpleNamespace(home=tmp_path, discovery_home=tmp_path)
        service = Services(config, None)
        service.runtime = SimpleNamespace(boot_id="boot", revision=7, transition=transitions.append)
        service.auth = SimpleNamespace(sessions={}, expire=lambda: None)
        service.on_shutdown = lambda: None
        capture = service.capture = Capture(config, service.runtime, None)
        capture.forwarder = SimpleNamespace(active=0)
        capture.jobs = SimpleNamespace(busy=lambda: False)
        capture.updates = SimpleNamespace(prepare_install=lambda download, boot: {"state": "prepared"})

        async def maintain():
            entered.set()
            await release.wait()
            if changed:
                service.runtime.revision += 1

        capture.maintain = maintain
        sweeper = asyncio.create_task(service._expire_sessions())
        issue = getattr(service, command)
        args = {"_body": {"expected_runtime_revision": 7, "download_id": "local"}}
        try:
            await asyncio.wait_for(entered.wait(), 5)
            # A blocked maintenance pass must still reject the command.
            with pytest.raises(AppError) as busy:
                await asyncio.wait_for(issue(args), 2)
            assert busy.value.code == "busy" and not service.updating and not transitions
            release.set()
            if changed:
                with pytest.raises(AppError) as stale:
                    await issue(args)
                assert stale.value.code == "revision_conflict" and not service.updating and not transitions
            else:
                result = await issue(args)
                assert result["state"] == ("draining" if command == "stop_service" else "prepared")
                assert service.updating and transitions == ["draining"]
        finally:
            sweeper.cancel()
            await asyncio.gather(sweeper, return_exceptions=True)

    asyncio.run(run())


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
