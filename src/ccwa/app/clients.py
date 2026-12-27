# feature_ids: CON-01, CON-04, CON-05, TOOL-06, NFR-05, NFR-06, NFR-07
"""Assemble registered client discovery, file health, plans and safe restore."""
import asyncio
import os
import time
from pathlib import Path

from ccwa.app.client_discovery import ClientDiscovery
from ccwa.app.client_inputs import ClientInputs
from ccwa.app.launch_artifacts import LaunchArtifacts
from ccwa.app.client_process import spawn, poll
from ccwa.app.directories import Directories
from ccwa.app.files import write_bytes
from ccwa.app.runtime import utc_now
from ccwa.core.errors import AppError
from ccwa.launch.config_patch import document
from ccwa.launch.health import claude_health
from ccwa.launch.plans import LaunchPlanner
from ccwa.launch.upstream_history import UpstreamHistory, revision


class Clients:
    def __init__(self, capture, *, environ=None, user_home=None, spawner=spawn, poller=poll):
        self.capture = capture
        self.config, self.runtime = capture.config, capture.runtime
        self.environ = dict(os.environ if environ is None else environ)
        self.directories = Directories(self.config.home, capture.sid, test_root=self.config.test_root)
        self.discovery = ClientDiscovery(self.environ, user_home or Path.home(), test_root=self.config.test_root)
        self.inputs = ClientInputs(self.config, self.discovery, self.directories)
        self.history = UpstreamHistory(capture.guard, self.config.home / "upstream-history",
            write=lambda path, data: write_bytes(path, data, capture.sid), clock=utc_now) if capture.guard else None
        self.artifacts = LaunchArtifacts(self.config.home / "launches", capture.sid)
        self.last_reap = 0
        self.planner = LaunchPlanner(self.config.home / "launches", self.runtime.port,
            inspect_client=lambda spec: asyncio.to_thread(self.inputs.inspect, spec),
            check_target=capture.check_line,
            register_line=self.register, retire_line=self.retire,
            private_write=lambda path, data: asyncio.to_thread(write_bytes, path, data, capture.sid),
            spawn=lambda *args, **kwargs: asyncio.to_thread(spawner, *args, **kwargs),
            poll_process=lambda handle: asyncio.to_thread(poller, handle),
            begin_capture=self.begin, end_capture=self.end,
            artifact_event=lambda plan, event: asyncio.to_thread(self.artifacts.event, plan, event))
        self.restoring = False
        self._errors = {}
        self.start_revisions = {}

    async def register(self, line):
        expected = self.start_revisions.pop(line.launch_id, None)
        if expected is not None:
            self.capture.recording.check_revision(expected)
        if self.restoring:
            raise AppError("busy")
        self.capture.routes.register(line)
        url = f"{line.upstream_scheme}://{line.upstream_authority}{line.base_path_bytes.decode('ascii')}"
        if line.base_query_bytes:
            url += "?"+line.base_query_bytes.decode("ascii")
        self.capture.line_specs[line.line_id] = {"upstream_url": url, "client": line.client,
            "client_version": line.client_version, "launch_id": line.launch_id,
            "origin_kind": "launch", "provider_hint": line.provider_hint, "base_query_forwarded": line.base_query_forwarded}
        self.runtime.changed()
        try:
            await self.capture._save_lines()
        except BaseException:
            self.capture.line_specs.pop(line.line_id, None)
            self.capture.routes.lines.pop(line.line_id, None)
            self.capture.routes.connections.pop(line.line_id, None)
            self.runtime.changed()
            raise

    async def retire(self, line_id):
        self.capture.routes.retire(line_id)
        self._error(("observation", line_id))
        self.capture.line_specs.pop(line_id, None)
        await self.capture._save_lines()
        self.runtime.changed()

    def begin(self, ids, owner):
        return self.capture.recording.start({"mode": "manual", "line_ids": ids,
            "expected_runtime_revision": self.runtime.revision}, owner)["recording_session_id"]

    def end(self, session_id):
        self.capture.recording.stop_session(session_id)

    @property
    def errors(self):
        return list(dict.fromkeys(self._errors.values()))

    @property
    def last_error(self):
        # Keep existing callers useful even when maintenance runs every minute.
        return next((code for code in reversed(self._errors.values())
                     if code not in {"launch_cleanup_unresolved", "client_observation_failed"}),
                    next(reversed(self._errors.values()), None))

    def _error(self, owner, code=None):
        if self._errors.get(owner) == code:
            return
        self._errors.pop(owner, None)
        if code:
            self._errors[owner] = code
        self.runtime.changed()

    def observe(self, line_id, **observation):
        owner = ("observation", line_id)
        try:
            matched = self.planner.observe(line_id, **observation)
        except Exception:
            self._error(owner, "client_observation_failed")
            return
        if owner in self._errors:
            self._error(owner)
        elif matched:
            self.runtime.changed()

    def profile(self, profile_id, client=None):
        profiles = self.capture.settings.view()["client_profiles"]
        profile = next((item for item in profiles if item["profile_id"] == profile_id), None)
        if profile is None or client and profile["client"] != client:
            raise AppError("not_found", details={"field": "profile_id"})
        return profile

    def health(self, client):
        if client not in ("claude", "opencode", "dsh"):
            raise AppError("not_found")
        if client != "claude" or self.capture.guard is None:
            return {"client": client, "observed_config_revision": None, "checked_at": utc_now(),
                "scope": "configuration_file", "findings": [], "capability": "unsupported_checks",
                "coverage": {"configuration": False, "live_client": False, "network_probe": False}}
        try:
            raw = self.capture.guard._read()
            config = document(raw)[1]
            lease = self.capture.guard.lease
            if lease and isinstance(config.get("env"), dict) and config["env"].get("ANTHROPIC_BASE_URL") == lease["patched_value"]:
                config = config | {"env":dict(config.get("env", {}))}
                if lease["original_present"]:
                    config["env"]["ANTHROPIC_BASE_URL"] = lease["original_value"]
                else:
                    config["env"].pop("ANTHROPIC_BASE_URL", None)
            from ccwa.app.client_health import local_listener, oauth_summary
            return claude_health(config, self.environ, self.capture.listeners(), revision=revision(raw), checked_at=utc_now(),
                local_port_open=local_listener(config, self.environ),
                oauth=oauth_summary(self.capture.guard.path.with_name(".credentials.json")), now_ms=time.time()*1000)
        except AppError as error:
            return {"client": client, "observed_config_revision": None, "checked_at": utc_now(),
                "scope": "configuration_file", "findings": [{"code": error.code, "severity": "error", "message_key": error.code,
                    "evidence_safe": {}, "remediation_action": {"kind":"inspect_config", "params":{}}, "requires_restart": True}],
                "capability": "supported", "coverage": {"configuration": False, "live_client": False, "network_probe": False}}

    async def maintain(self):
        if time.monotonic() - self.last_reap >= 60:
            self.last_reap = time.monotonic()
            remaining = await asyncio.to_thread(self.artifacts.reap)
            self._error("cleanup", "launch_cleanup_unresolved" if remaining else None)
        if self.history and not self.restoring and not self.capture.guard_lock.locked():
            try:
                async with self.capture.guard_lock:
                    await asyncio.to_thread(self.history.observe)
                self._error("history")
            except (AppError, OSError) as error:
                self._error("history", error.code if isinstance(error, AppError) else "storage_unavailable")
        for key, plan in tuple(self.planner.plans.items()):
            if plan.state.startswith("running_"):
                try:
                    before = plan.state
                    await self.planner.poll(key)
                    self._error(("poll", key))
                    if before != plan.state:
                        self.runtime.changed()
                except AppError as error:
                    self._error(("poll", key), error.code)

    def queue_auto_start(self, owner):
        if self.capture.settings.view()["recording"]["auto_start"] and not self.capture.recording.active():
            self.capture.auto_owners.add(owner)

    async def auto_start(self, owner):
        settings = self.capture.settings.view()["recording"]
        if not settings["auto_start"] or self.capture.recording.active():
            return
        try:
            if settings["default_mode"] == "takeover":
                report = await asyncio.to_thread(self.health, "claude")
                if report["capability"] != "supported" or any(item["severity"] == "error" for item in report["findings"]):
                    raise AppError("client_config_invalid")
            for line_id in settings["line_ids"]:
                await self.capture.check_line(self.capture.routes.resolve(line_id))
            await self.capture.execute("recording.start", {"_body": {"mode": settings["default_mode"],
                "line_ids": settings["line_ids"], "expected_runtime_revision": self.runtime.revision}, "_context": {"owner": owner}})
            self._error("auto")
        except AppError as error:
            self._error("auto", error.code)

    async def execute(self, operation, args):
        context, body = args.get("_context", {}), args.get("_body", {})
        client = context.get("path", {}).get("name")
        if operation == "clients.list":
            detected = await asyncio.to_thread(self.discovery.detect)
            profiles = self.capture.settings.view()["client_profiles"]
            return {"items": [dict(detected[name].public(), installed=True) if name in detected else {
                "client": name, "version": None, "executable_id": None, "platform": self.discovery.platform,
                "verified": False, "installed": False} for name in ("claude", "opencode", "dsh")],
                "profiles": [{key: item[key] for key in ("profile_id", "client", "executable_id", "cwd_token", "client_profile", "capture")} for item in profiles],
                "launches": [item.record() for item in self.planner.plans.values()]}
        if operation == "ui.directories.list":
            return {"items": await asyncio.to_thread(self.directories.public)}
        if operation in ("ui.clients.interrupted", "ui.clients.cleanup"):
            active = {line.launch_id for line in self.capture.routes.lines.values()
                      if line.origin_kind == "launch" and line.state == "active"}
            # A release can still roll back until its durable write succeeds.
            active.update(line.launch_id for line in self.capture.releasing_lines.values()
                          if line.origin_kind == "launch")
            local = {plan.plan_id: (plan.state == "outcome_unknown" and plan.handle is None
                                    and plan.launch_owner is not None and plan.launch_owner == context.get("owner"))
                     for plan in self.planner.plans.values()}
            if operation == "ui.clients.interrupted":
                return {"items": await asyncio.to_thread(self.artifacts.interrupted, active, local)}
            if body.get("confirmed_exited") is not True:
                raise AppError("outcome_unknown")
            result = await asyncio.to_thread(self.artifacts.confirm_cleanup, body["plan_id"],
                                             body["expected_revision"], active, local)
            self.last_reap = 0
            self.runtime.changed()
            return result
        if operation == "clients.health":
            return await asyncio.to_thread(self.health, client)
        if operation == "clients.history":
            if client != "claude" or not self.history:
                raise AppError("capability_unavailable")
            return {"items": await asyncio.to_thread(self.history.public)}
        if operation == "clients.restore":
            if client != "claude" or not self.history:
                raise AppError("capability_unavailable")
            async with self.capture.guard_lock:
                if self.capture.recording.active() or self.restoring:
                    raise AppError("recording_active")
                self.restoring = True
                try:
                    result = await asyncio.to_thread(self.history.restore, body["history_id"], body["expected_revision"])
                    self.runtime.changed()
                    return result
                finally:
                    self.restoring = False
        if self.restoring:
            raise AppError("busy")
        if operation == "ui.clients.prepare":
            return await self.planner.prepare(self.profile(body["profile_id"]) | {"allow_unverified": body.get("allow_unverified", False)})
        if operation in ("clients.launch", "ui.clients.start"):
            self.capture.recording.check_revision(body["expected_runtime_revision"])
            plan_id = body.get("plan_id")
            if operation == "clients.launch":
                plan_id = (await self.planner.prepare(self.profile(body["profile_id"], client) | {"allow_unverified": body.get("allow_unverified", False)}))["plan_id"]
            plan = self.planner.plans.get(plan_id)
            if plan is None:
                raise AppError("not_found")
            if plan.state == "prepared":
                self.start_revisions[plan.launch_id] = body["expected_runtime_revision"]
            try:
                result = await self.planner.start(plan_id, context["owner"])
            finally:
                self.start_revisions.pop(plan.launch_id, None)
            self.runtime.changed()
            return result
        raise AppError("unknown_operation")
