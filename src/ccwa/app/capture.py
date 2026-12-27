# feature_ids: REC-01, REC-04, REC-05, REC-09, CON-02, CON-05, NFR-07
"""Assemble transport, ownership and durable recording resources."""
import asyncio
import json
from uuid import UUID

from ccwa.app.files import HomeLock, read_json, write_bytes, write_json, write_user_config
from ccwa.app.recording import Recording
from ccwa.core.errors import AppError
from ccwa.proxy.forward import Forwarder
from ccwa.proxy.guards import check_target, inspect_target
from ccwa.proxy.routes import Routes, parse_line
from ccwa.launch.takeover import Takeover


class Capture:
    def __init__(self, config, runtime, sid):
        self.config, self.runtime, self.sid = config, runtime, sid
        self.routes = Routes()
        self.recording = Recording(runtime, self.routes)
        self.store = None
        self.artifacts = None
        self.forwarder = None
        self.line_specs = {}
        self.releasing_lines = {}
        self.line_warnings = {}
        self.known_listeners = ()
        self.guard = None
        self.pending_detach = set()
        self.guard_lock = None
        self.derived = None
        self.reads = None
        self.workers = None
        self.last_health = None
        self.jobs = None
        self.settings = None
        self.management = None
        self.snapshot_reads = None
        self.storage_catalog = None
        self.models = None
        self.model_reads = None
        self.analysis = None
        self.discovery = None
        self.clients = None
        self.auto_owners = set()
        self.retention = None
        self.updates = None

    def listeners(self):
        return [("127.0.0.1", self.runtime.port), ("localhost", self.runtime.port), *self.known_listeners]

    def refresh_listeners(self):
        listeners = []
        # Scan only bounded, validated public records; no network on runtime reads.
        for path in list(self.config.discovery_home.glob("*.json"))[:256]:
            try:
                item = read_json(path)
                if item and type(item.get("port")) is int:
                    listeners.append(("127.0.0.1", item["port"]))
            except (OSError, ValueError):
                continue
        self.known_listeners = tuple(listeners)

    async def start(self):
        from ccwa.app.settings import Settings
        self.settings = Settings(self.config.home, self.sid, self.runtime.changed)
        await asyncio.to_thread(self.settings.start)
        from ccwa.store import CaptureStore
        from ccwa.store.artifacts import ArtifactStore
        self.store = CaptureStore(self.config.home, capture_timezone="local")
        await asyncio.to_thread(self.store.start)
        self.artifacts = ArtifactStore(self.config.home)
        await asyncio.to_thread(self.artifacts.start)
        from ccwa.query.jobs import JobManager
        self.jobs = JobManager(self.artifacts)
        from ccwa.store.derived import DerivedStore
        from ccwa.query.reads import ReadService
        from ccwa.query.workers import ReplayWorkers
        self.derived = DerivedStore(self.store.catalog, self.artifacts)
        await asyncio.to_thread(self.derived.start)
        self.reads = ReadService(self.store, self.derived, self.artifacts, jobs=self.jobs)
        self.workers = ReplayWorkers(self.store, self.derived, self.runtime.changed, jobs=self.jobs,
            cache_days=lambda: self.settings.view()["retention"]["cache_days"])
        from ccwa.query.management import ManagementService
        self.management = ManagementService(self.store, self.derived, self.artifacts, self.jobs, self.reads,
            rebuild=self.workers.rebuild, validate_rebuild=self.workers.validate_rebuild)
        await asyncio.to_thread(self.management.start)
        from ccwa.app.retention import RetentionPolicy
        self.retention = RetentionPolicy(self.settings, self.management)
        self.settings.retention_preview = self.retention.validate_save
        self.management.delete_guard = self.retention.deletion_guard
        from ccwa.query.snapshot_reads import SnapshotReads
        self.snapshot_reads = SnapshotReads(self.management.snapshots)
        await asyncio.to_thread(self.snapshot_reads.start)
        from ccwa.query.storage_catalog import StorageCatalog
        self.storage_catalog = StorageCatalog(self.store.catalog, self.artifacts)
        await asyncio.to_thread(self.storage_catalog.start)
        from ccwa.app.outbound import tls_context
        from ccwa.app.model_client import ModelClient
        from ccwa.query.model_service import ModelService
        from ccwa.query.model_reads import ModelReads
        tls = await asyncio.to_thread(tls_context)
        model_client = ModelClient(tls, self.listeners)
        self.models = ModelService(self.jobs, self.reads, self.management.snapshots,
            self.settings.model, self.settings.test_model, model_client.send)
        await asyncio.to_thread(self.models.start)
        self.model_reads = ModelReads(self.models.results)
        await asyncio.to_thread(self.model_reads.start)
        from ccwa.query.analysis_service import AnalysisService
        self.analysis = AnalysisService(self.reads, self.jobs, snapshots=self.management.snapshots)
        await asyncio.to_thread(self.analysis.start)
        from ccwa.query.discovery_service import DiscoveryService
        self.discovery = DiscoveryService(self.reads, self.jobs)
        await asyncio.to_thread(self.discovery.start)
        from ccwa.app.updates import Updates
        self.updates = Updates(self.config.home, self.sid, self.runtime.resources.version, self.jobs)
        await asyncio.to_thread(self.updates.start)
        await asyncio.to_thread(self.jobs.start)
        await self.workers.start()
        await asyncio.to_thread(self.refresh_listeners)
        self.guard_lock = asyncio.Lock()
        if self.config.claude_settings is not None:
            loop = asyncio.get_running_loop()
            def target_check(address):
                return asyncio.run_coroutine_threadsafe(check_target(parse_line({"upstream_url": address}),
                    self.listeners()), loop).result(timeout=12)
            self.guard = Takeover(self.config.claude_settings, self.config.home / "takeover",
                self.runtime.boot_id, self.config.legacy_homes, lock_factory=HomeLock,
                private_write=lambda path, data: write_bytes(path, data, self.sid), target_check=target_check,
                replace_config=lambda path, data: write_user_config(path, data, self.sid),
                restore_check=lambda address: inspect_target(parse_line({"upstream_url": address}), self.listeners()))
            await asyncio.to_thread(self.guard.recover)
        state = await asyncio.to_thread(read_json, self.config.home / "lines.json") or {"lines": []}
        for item in state["lines"]:
            line = parse_line(item["spec"], line_id=str(UUID(item["line_id"])))
            self.routes.register(line)
            self.line_specs[line.line_id] = item["spec"]
        from ccwa.app.clients import Clients
        self.clients = Clients(self)
        self.forwarder = Forwarder(self.routes, self.store, self.listeners, self.runtime.changed, tls=tls, observed=self.clients.observe)
        await self.forwarder.start()
        # The first idle maintenance tick must not invalidate a confirmation
        # issued against the same health and catalog state at startup.
        self.last_health = self._health_summary()

    def _health_summary(self):
        health = self.store.health() if self.store else {}
        return (health.get("failed_count"), health.get("dropped_count"), health.get("last_error"),
                health.get("catalog_revision"))

    async def configure(self, operation, arguments):
        return await self.settings.execute(operation, arguments)

    async def retention_preview(self, arguments):
        return await self.retention.execute(arguments)

    async def manage(self, operation, arguments):
        return await self.management.execute(operation, arguments)

    async def snapshots(self, operation, arguments):
        return await self.snapshot_reads.execute(operation, arguments)

    async def catalog(self, arguments):
        return await self.storage_catalog.execute(arguments)

    async def model(self, operation, arguments):
        return await self.models.execute(operation, arguments)

    async def model_result(self, operation, arguments):
        return await self.model_reads.execute(operation, arguments)

    async def analyze(self, operation, arguments):
        return await self.analysis.execute(operation, arguments)

    async def client(self, operation, arguments):
        return await self.clients.execute(operation, arguments)

    async def discover(self, operation, arguments):
        return await self.discovery.execute(operation, arguments)

    async def update(self, operation, arguments):
        return await self.updates.execute(operation, arguments)

    async def close(self):
        self.recording.stop()
        failures = []
        async def close_resource(name, operation, *, threaded=False):
            try:
                if threaded:
                    await asyncio.to_thread(operation)
                else:
                    await operation()
                return True
            except Exception:
                failures.append(name)
                return False
        if self.guard is not None:
            if await close_resource("restore", self.guard.close, threaded=True):
                self.guard = None
        if self.forwarder is not None:
            if await close_resource("forwarder", self.forwarder.close):
                self.forwarder = None
        if self.workers is not None:
            if await close_resource("workers", self.workers.close):
                self.workers = None
        if self.jobs is not None:
            if await close_resource("jobs", self.jobs.close, threaded=True):
                self.jobs = None
        if self.store is not None:
            if await close_resource("store", self.store.close, threaded=True):
                self.store = None
        if self.artifacts is not None:
            if await close_resource("artifacts", self.artifacts.close, threaded=True):
                self.artifacts = None
        if failures:
            raise AppError("storage_unavailable", details={"shutdown_components": failures})

    def view(self):
        active = self.recording.active()
        health = self.store.health() if self.store else {}
        derivation = dict(self.workers.health) if self.workers else {}
        if self.derived:
            derivation.update(self.derived.snapshot_health())
        return {"recording_state": "recording" if active else "stopped",
                "recording_sessions": active,
                "active_connections": self.forwarder.active if self.forwarder else 0,
                "active_lines": sum(line.state == "active" for line in self.routes.lines.values()),
                "catalog_revision": health.get("catalog_revision", 0),
                "config_revision": self.settings.view()["revision"] if self.settings else 0,
                "health": {"recording": "degraded" if health.get("degraded") else "healthy",
                           "capture": health,
                           "derivation": derivation,
                           "clients": {"last_error": self.clients.last_error if self.clients else None,
                                       "errors": self.clients.errors if self.clients else []},
                           "retention": {"last_error": self.retention.last_error if self.retention else None,
                                         "last_job": self.retention.last_job if self.retention else None},
                           "restore": self.guard.last_result if self.guard else None,
                           "upstreams": self.upstream_warnings()}}

    def upstream_warnings(self):
        values = []
        for line in self.routes.lines.values():
            if line.state != "active":
                continue
            warnings = self.line_warnings.get(line.line_id)
            if warnings is None:
                try:
                    warnings = inspect_target(line, self.listeners())
                except AppError as error:
                    warnings = (error.code,)
            if warnings:
                values.append({"line_id":line.line_id, "warnings":list(warnings)})
        if self.guard and self.guard.lease and self.guard.lease.get("warnings"):
            values.append({"line_id":None, "warnings":self.guard.lease["warnings"]})
        return values

    async def check_line(self, line):
        warnings = await check_target(line, self.listeners())
        self.line_warnings[line.line_id] = warnings
        return warnings

    def detach(self, owner):
        self.auto_owners.discard(owner)
        self.recording.stop(owner)
        self.pending_detach.add(owner)

    async def restore_owner(self, owner=None):
        async with self.guard_lock:
            if self.guard is not None and self.guard.lease is not None:
                if owner is None or self.guard.lease["control_session_id"] == owner:
                    result = await asyncio.to_thread(self.guard.release)
                    self.runtime.changed()
                    if result["status"] == "retry_required":
                        raise AppError("config_changed")
            if owner is not None:
                self.pending_detach.discard(owner)

    async def maintain(self):
        if self.retention is not None:
            await asyncio.to_thread(self.retention.tick)
        for owner in tuple(self.auto_owners):
            self.auto_owners.discard(owner)
            await self.clients.auto_start(owner)
        if self.clients is not None:
            await self.clients.maintain()
        summary = self._health_summary()
        if summary != self.last_health:
            self.last_health = summary
            self.runtime.changed()
        if self.guard is not None and self.guard.lease is not None and self.guard.lease["state"] == "restore_pending":
            self.pending_detach.add(self.guard.lease["control_session_id"])
        for owner in tuple(self.pending_detach):
            try:
                await self.restore_owner(owner)
            except AppError:
                # The guard retains restore_pending and exposes its last result.
                continue
        if self.guard is not None and not self.guard_lock.locked():
            async with self.guard_lock:
                try:
                    result = await asyncio.to_thread(self.guard.inspect_external_change)
                except (OSError, AppError):
                    lease = self.guard.lease
                    self.guard.last_result = {"lease_id": lease["lease_id"] if lease else None,
                                              "status": "retry_required", "error": "client_config_invalid"}
                    if lease:
                        self.recording.stop(lease["control_session_id"])
                        lease["state"] = "restore_pending"
                        self.pending_detach.add(lease["control_session_id"])
                    self.runtime.changed()

                    return
                if result is not None:
                    self.recording.stop(result[0])
                    self.runtime.changed()

    async def read(self, operation, arguments):
        return await self.reads.execute(operation, arguments)

    async def job(self, operation, arguments):
        return await self.jobs.execute(operation, arguments)

    async def _save_lines(self):
        state = {"lines": [{"line_id": key, "spec": spec} for key, spec in self.line_specs.items()
                            if self.routes.resolve(key).state == "active"]}
        if len(json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > 65536:
            raise AppError("input_too_large", details={"reason": "line_configuration_budget"})
        await asyncio.to_thread(write_json, self.config.home / "lines.json", state, self.sid)

    async def execute(self, operation, arguments):
        if operation == "ui.lines.list":
            return {"items": [line.summary(self.runtime.port) for line in self.routes.lines.values() if line.state == "active"]}
        body, context = arguments["_body"], arguments["_context"]
        owner = context["owner"]
        if operation == "ui.lines.save":
            line = parse_line(body)
            await self.check_line(line)
            self.routes.register(line)
            self.line_specs[line.line_id] = body
            try:
                await self._save_lines()
            except BaseException:
                self.line_specs.pop(line.line_id)
                self.routes.lines.pop(line.line_id)
                self.routes.connections.pop(line.line_id)
                raise
            self.runtime.changed()
            return line.summary(self.runtime.port)
        if operation == "ui.lines.release":
            self.recording.check_revision(body["expected_runtime_revision"])
            line_id = context["path"]["id"]
            previous = self.routes.resolve(line_id)
            specification = self.line_specs.get(line_id)
            self.routes.retire(line_id)
            self.line_specs.pop(line_id, None)
            self.releasing_lines[line_id] = previous
            try:
                await self._save_lines()
            except BaseException:
                self.routes.lines[line_id] = previous
                if specification is not None:
                    self.line_specs[line_id] = specification
                raise
            finally:
                self.releasing_lines.pop(line_id, None)
            self.runtime.changed()
            return self.runtime.view()
        if operation == "recording.start":
            if self.clients and self.clients.restoring:
                raise AppError("busy")
            takeover = body["mode"] == "takeover"
            if takeover and (self.guard is None or len(body["line_ids"]) != 1):
                raise AppError("client_config_invalid")
            previous_sessions = set(self.recording.sessions)
            session = self.recording.start(body, owner, allow_takeover=takeover)
            if takeover and session["recording_session_id"] not in previous_sessions:
                try:
                    async with self.guard_lock:
                        line = self.routes.resolve(body["line_ids"][0])
                        await asyncio.to_thread(self.guard.acquire, line.summary(self.runtime.port)["proxy_url"],
                                                owner, session["recording_session_id"])
                    if self.recording.sessions[session["recording_session_id"]]["state"] != "starting":
                        await self.restore_owner(owner)
                        raise AppError("revision_conflict")
                    self.recording.finish_start(session["recording_session_id"], True)
                    session = dict(self.recording.sessions[session["recording_session_id"]])
                except BaseException:
                    self.recording.finish_start(session["recording_session_id"], False)
                    await self.restore_owner(owner)
                    raise
            return {"session": session, "runtime": self.runtime.view()}
        if operation == "recording.stop":
            self.recording.check_revision(body["expected_runtime_revision"])
            self.recording.stop()
            await self.restore_owner()
            return self.runtime.view()
        raise AppError("unknown_operation")
