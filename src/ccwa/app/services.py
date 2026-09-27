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
            credential = secrets.token_urlsafe(32)
            self.auth = ControlSessions(instance_id, self.runtime.boot_id, credential, self.runtime.changed)
            write_json(self.config.home / "running.json", self.runtime.record(), self.sid)
            self.listener = self._bind()
            self.runtime.port = self.listener.getsockname()[1]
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
            if failures:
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


def build_services(config: Config, resources: Resources) -> Services:
    """Construction only. File, process and network work starts in start()."""
    return Services(config, resources)
