# feature_ids: APP-03, APP-04, NFR-05, NFR-07
"""Own the runtime lock, HTTP listener and control sessions in explicit order."""
import asyncio
import json
from pathlib import Path
import secrets
import socket
import sys
from uuid import UUID, uuid4

from ccwa.core.errors import AppError
from ccwa.query.registry import build_registry
from ccwa.app.auth import ControlSessions
from ccwa.app.config import Config
from ccwa.app.discovery import verify
from ccwa.app.files import HomeLock, current_user_sid, read_json, write_json
from ccwa.app.http import make_application
from ccwa.app.resources import Resources
from ccwa.app.runtime import Runtime, runtime_schema, utc_now
from ccwa.app.capture import Capture
from ccwa.app.recording import session_schema
from ccwa.query.capture_contracts import register_capture
from ccwa.query.read_contracts import register_reads
from ccwa.query.job_contracts import register_jobs
from ccwa.query.settings_contracts import register_settings
from ccwa.query.timeline_contracts import register_timeline
from ccwa.query.thread_contracts import register_threads
from ccwa.query.management_contracts import register_management
from ccwa.query.snapshot_reads import register_snapshot_reads
from ccwa.query.usage import register_usage, read_usage
from ccwa.query.storage_catalog import register_storage_catalog
from ccwa.query.model_contracts import register_models
from ccwa.query.analysis_contracts import register_analysis
from ccwa.query.client_contracts import register_clients
from ccwa.query.discovery_contracts import register_discovery
from ccwa.query.update_contracts import register_updates
from ccwa.query.system_contracts import register_system


class Services:
    def __init__(self, config: Config, resources: Resources):
        self.config = config
        self.resources = resources
        self.lock = HomeLock(config.home / "service.lock")
        self.runtime = None
        self.registry = None
        self.auth = None
        self.runner = None
        self.listener = None
        self.sweeper = None
        self.sid = None
        self.owns_home = False
        self.capture = None
        self.management_active = 0
        self.usage = None
        self.updating = False
        self._maintenance_done = asyncio.Event()
        self._maintenance_done.set()
        self.on_shutdown = None

    def report_error(self, request_id: str) -> None:
        print(json.dumps({"event": "internal_error", "request_id": request_id}), file=sys.stderr, flush=True)

    async def start(self) -> dict:
        """Return ready or a verified attachment; no readiness on failed startup."""
        self.config.home.mkdir(parents=True, exist_ok=True)
        if not self.lock.acquire():
            deadline = asyncio.get_running_loop().time() + 5
            while asyncio.get_running_loop().time() < deadline:
                try:
                    record = read_json(self.config.home / "runtime.json")
                except (OSError, ValueError):
                    record = None
                current = await verify(record)
                if current is not None:
                    return {"event": "attached", **{key: current[key] for key in (
                        "instance_id", "boot_id", "pid", "port", "version", "started_at")}}
                await asyncio.sleep(0.1)
            raise AppError("busy", message="An existing service is starting or recovering")
        self.owns_home = True
        try:
            self.sid = current_user_sid()
            self.config.discovery_home.mkdir(parents=True, exist_ok=True)
            identity_path = self.config.home / "instance.json"
            identity = read_json(identity_path)
            if identity is None:
                identity = {"instance_id": str(uuid4())}
                write_json(identity_path, identity, self.sid)
            instance_id = str(UUID(identity["instance_id"]))
            previous = read_json(self.config.home / "exit.json")
            if read_json(self.config.home / "running.json") is not None:
                previous = {"reason": "unclean", "at": utc_now()}
            self.runtime = Runtime(instance_id, self.resources, self.config.mode, previous)
            self.registry = build_registry(self.runtime.view, runtime_schema=runtime_schema())
            self.capture = Capture(self.config, self.runtime, self.sid)
            register_capture(self.registry, runtime_schema(), session_schema(), self.capture.execute)
            register_reads(self.registry, self.capture.read)
            register_jobs(self.registry, self.capture.job)
            register_settings(self.registry, self.capture.configure, self.capture.retention_preview)
            register_updates(self.registry, self.capture.update, self.prepare_update)
            register_system(self.registry, self.system_info, self.stop_service)
            register_timeline(self.registry, self.capture.read)
            register_threads(self.registry, self.capture.read)
            register_management(self.registry, self.capture.manage, rebuild_enabled=True)
            register_snapshot_reads(self.registry, self.capture.snapshots)
            register_storage_catalog(self.registry, self.capture.catalog)
            register_models(self.registry, self.capture.model, self.capture.model_result)
            register_analysis(self.registry, self.capture.analyze)
            register_clients(self.registry, self.capture.client)
            register_discovery(self.registry, self.capture.discover)
            register_usage(self.registry, lambda arguments: read_usage(self.usage, self.registry, arguments))
            credential = secrets.token_urlsafe(32)
            self.auth = ControlSessions(instance_id, self.runtime.boot_id, credential, self.runtime.changed,
                                        detached=self.capture.detach)
            write_json(self.config.home / "running.json", self.runtime.record(), self.sid)
            self.listener = self._bind()
            self.runtime.port = self.listener.getsockname()[1]
            await self.capture.start()
            from ccwa.store.usage import UsageStore
            self.usage = UsageStore(self.capture.artifacts)
            await asyncio.to_thread(self.usage.start)
            self.runtime.capture_view = self._capture_view
            from aiohttp import web
            self.runner = web.AppRunner(make_application(self), auto_decompress=False,
                                        handler_cancellation=True, access_log=None, shutdown_timeout=5)
            await self.runner.setup()
            await web.SockSite(self.runner, self.listener).start()
            self.runtime.transition("serving")
            if await verify(self.runtime.record()) is None:
                raise AppError("internal", message="Service readiness verification failed")
            record = self.runtime.record()
            write_json(self.config.home / "control.json", {
                "instance_id": instance_id, "boot_id": self.runtime.boot_id, "credential": credential}, self.sid)
            write_json(self.config.home / "runtime.json", record, self.sid)
            write_json(self.config.home / "port.json", {"last_port": self.runtime.port}, self.sid)
            write_json(self.config.discovery_home / f"{instance_id}.json", record, self.sid)
            self.sweeper = asyncio.create_task(self._expire_sessions())
            if self.config.mode == "serve":
                self.capture.clients.queue_auto_start(f"service:{self.runtime.boot_id}")
            return {"event": "ready", **record}
        except BaseException:
            await self.close(reason="startup_failed")
            raise

    def _bind(self) -> socket.socket:
        previous = read_json(self.config.home / "port.json") or {}
        candidates = [self.config.preferred_port, previous.get("last_port"), 5055, *range(5150, 5250)]
        tried = set()
        for port in candidates:
            if type(port) is not int or not 1024 <= port <= 65535 or port in tried:
                continue
            tried.add(port)
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if sys.platform == "win32":
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                else:
                    # On POSIX an old connection in TIME_WAIT can outlive the service.
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind(("127.0.0.1", port))
                listener.setblocking(False)
                listener.listen(128)
                return listener
            except OSError:
                listener.close()
        raise AppError("busy", message="No available loopback port")

    async def _expire_sessions(self) -> None:
        while True:
            await asyncio.sleep(1)
            self.auth.expire()
            await asyncio.to_thread(self.capture.refresh_listeners)
            if not self.updating:
                self._maintenance_done.clear()
                try:
                    await self.capture.maintain()
                finally:
                    self._maintenance_done.set()

    async def _check_drain_revision(self, expected):
        self.capture.recording.check_revision(expected)
        if not self._maintenance_done.is_set():
            # A periodic tick can overlap an otherwise idle stop or update.
            # Only the wait is bounded. Never interrupt the maintenance work.
            try:
                await asyncio.wait_for(self._maintenance_done.wait(), .25)
            except TimeoutError:
                pass
            self.capture.recording.check_revision(expected)

    def _in_use(self):
        return (self.updating or not self._maintenance_done.is_set() or self.capture.forwarder.active
                or self.capture.jobs.busy() or self.management_active > 1
                or (self.capture.guard and self.capture.guard.lease) or self.on_shutdown is None
                or sum(not item.detached for item in self.auth.sessions.values()) > 1)

    async def prepare_update(self, arguments):
        body = arguments["_body"]
        await self._check_drain_revision(body["expected_runtime_revision"])
        if self.capture.recording.active():
            raise AppError("recording_active")
        if (self._in_use()
                or any(line.state == "active" and line.origin_kind == "launch" for line in self.capture.routes.lines.values())):
            raise AppError("busy", details={"reason": "update_requires_idle_service"})
        self.updating = True
        try:
            result = await asyncio.to_thread(self.capture.updates.prepare_install, body["download_id"], self.runtime.boot_id)
        except BaseException:
            self.updating = False
            raise
        self.runtime.transition("draining")
        asyncio.get_running_loop().call_later(.3, self.on_shutdown)
        return result

    async def system_info(self, arguments):
        from ccwa.app.system_info import inspect
        return await inspect(self.config, self.runtime)

    async def stop_service(self, arguments):
        await self._check_drain_revision(arguments["_body"]["expected_runtime_revision"])
        if self.capture.recording.active():
            raise AppError("recording_active")
        if any(line.state == "active" for line in self.capture.routes.lines.values()):
            raise AppError("busy", details={"reason": "release_forwarding_lines_first"})
        if self._in_use():
            raise AppError("busy", details={"reason": "stop_requires_idle_service"})
        # Stop accepting mutations/forwarding before yielding for the durable
        # command response. The HTTP runner drains existing replies on close.
        self.updating = True
        self.runtime.transition("draining")
        asyncio.get_running_loop().call_later(.3, self.on_shutdown)
        return {"state": "draining", "boot_id": self.runtime.boot_id,
                "runtime_revision": self.runtime.revision}

    def _capture_view(self):
        return {**self.capture.view(), "capabilities": [spec.operation_id for spec in self.registry.specs()]}

    def _remove_own(self, path: Path) -> None:
        try:
            record = read_json(path)
            if record is not None and record.get("boot_id") == self.runtime.boot_id:
                path.unlink()
        except (OSError, ValueError):
            print(json.dumps({"event": "cleanup_incomplete", "file": path.name}), file=sys.stderr, flush=True)

    async def close(self, *, reason: str = "clean") -> None:
        if not self.owns_home:
            return
        failures = []
        try:
            if self.sweeper is not None:
                self.sweeper.cancel()
                try:
                    await self.sweeper
                except asyncio.CancelledError:
                    pass
                self.sweeper = None
            if self.runtime is not None:
                self.runtime.transition("draining")
            if self.auth is not None:
                self.auth.sessions.clear()
            if self.runner is not None:
                try:
                    await self.runner.cleanup()
                    self.runner = None
                except Exception:
                    failures.append("http_runner")
            if self.listener is not None:
                try:
                    self.listener.close()
                    self.listener = None
                except OSError:
                    failures.append("listener")
            if self.capture is not None and not failures:
                try:
                    if self.usage is not None:
                        await asyncio.to_thread(self.usage.close)
                        self.usage = None
                    await self.capture.close()
                    self.capture = None
                    self.runtime.capture_view = None
                except Exception:
                    failures.append("capture")
            if failures:
                print(json.dumps({"event": "shutdown_incomplete", "components": failures}), file=sys.stderr, flush=True)
                raise AppError("internal", message="Shutdown incomplete; runtime ownership retained",
                               details={"components": failures})
            if self.runtime is not None:
                self.runtime.transition("stopped")
                write_json(self.config.home / "exit.json", {"reason": reason, "at": utc_now()}, self.sid)
                for path in (self.config.home / "runtime.json", self.config.home / "control.json",
                             self.config.home / "running.json",
                             self.config.discovery_home / f"{self.runtime.instance_id}.json"):
                    self._remove_own(path)
        except BaseException:
            # Keep ownership and unfinished handles so close() can be retried.
            # If the process exits, the OS releases handles and the dirty marker
            # truthfully reports an unclean exit at the next start.
            raise
        else:
            self.lock.close()
            self.owns_home = False
            if self.runtime is not None:
                print(json.dumps({"event": "exit", "reason": reason, "at": utc_now(),
                                  **self.runtime.record()}), flush=True)


def build_services(config: Config, resources: Resources) -> Services:
    """Construction only. File, process and network work starts in start()."""
    return Services(config, resources)
