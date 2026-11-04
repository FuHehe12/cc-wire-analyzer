# feature_ids: CON-01, CON-02, CON-05, NFR-02, NFR-05, NFR-06, NFR-07
"""Private launch plans, explicit dependencies and fail-closed version gates.

App resolves registered IDs, effective configuration and process identity.
This layer neither searches user homes nor reads their credentials. The spawn
callback receives an argv array with shell=False, never a command string.
"""
from dataclasses import dataclass, field
import asyncio
import hashlib
import inspect as inspection
from pathlib import Path
import time
from typing import Mapping
from uuid import uuid4

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.client_identity import wire_client, wire_protocol
from ccwa.core.schema import freeze_json, json_value
from ccwa.launch.adapters import claude, opencode, dsh
from ccwa.launch.adapters.common import encoded, immutable_environment, text
from ccwa.proxy.routes import parse_line

# Recorded Windows wire probes in docs/参考/协议方言与客户端接线调研.md.
# This does not imply macOS terminal/exit acceptance or later-version support.
VERIFIED = frozenset({("claude", "2.1.280", "win32"), ("opencode", "2.0.15", "win32"),
                      ("dsh", "0.1.5-rc.1", "win32")})
ADAPTERS = {"claude": claude, "opencode": opencode, "dsh": dsh}


@dataclass(frozen=True)
class ClientInspection:
    client: str
    version: str
    platform: str
    executable_id: str
    cwd_token: str
    command: tuple[str, ...]
    cwd: Path
    config: Mapping = field(repr=False)
    environment: Mapping[str, str] = field(repr=False)
    config_revision: str = ""
    dependencies: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "command", tuple(self.command))
        object.__setattr__(self, "config", freeze_json(self.config))
        object.__setattr__(self, "environment", immutable_environment(self.environment))
        object.__setattr__(self, "dependencies", freeze_json(self.dependencies))


@dataclass(frozen=True)
class ProcessHandle:
    pid: int
    process_started_at: str
    opaque: object = field(repr=False, compare=False)
    # False when a terminal/launcher intermediary cannot identify its real child.
    reliable_identity: bool = False


@dataclass
class LaunchPlan:
    plan_id: str
    launch_id: str
    spec: Mapping = field(repr=False)
    inspected: ClientInspection = field(repr=False)
    input_digest: str = field(repr=False)
    argv: tuple[str, ...] = field(repr=False)
    env_overlay: Mapping = field(repr=False)
    files: Mapping = field(repr=False)
    directory: Path = field(repr=False)
    lines: tuple = field(repr=False)
    warnings: tuple[str, ...]
    expires_at: float
    deadline: float = field(repr=False)
    state: str = "prepared"
    handle: ProcessHandle | None = field(default=None, repr=False)
    capture_token: object = field(default=None, repr=False)
    exit_code: int | None = None
    active_line_ids: list[str] = field(default_factory=list, repr=False)
    expected_protocols: dict = field(default_factory=dict, repr=False)
    observed: dict = field(default_factory=dict)
    traffic_deadline: float | None = field(default=None, repr=False)

    def public(self):
        return {"plan_id": self.plan_id, "launch_id": self.launch_id, "client": self.inspected.client,
                "client_version": self.inspected.version, "executable_id": self.inspected.executable_id,
                "line_ids": [line.line_id for line in self.lines],
                "upstream_summary": [f"{line.upstream_scheme}://{line.upstream_authority}{line.base_path_bytes.decode('ascii')}" for line in self.lines],
                "warnings": list(self.warnings), "expires_at": self.expires_at, "state": self.state}

    def record(self):
        return {"launch_id": self.launch_id, "client": self.inspected.client,
                "client_version": self.inspected.version, "line_ids": [line.line_id for line in self.lines],
                "pid": self.handle.pid if self.handle else None,
                "process_started_at": self.handle.process_started_at if self.handle else None,
                "state": self.state, "exit_code": self.exit_code, "observation": dict(self.observed)}


async def call(function, *args, **kwargs):
    value = function(*args, **kwargs)
    return await value if inspection.isawaitable(value) else value


def validate_spec(spec):
    data = json_value(spec)
    allowed = {"client", "executable_id", "cwd_token", "profile_id", "client_profile", "argv", "capture", "upstreams", "allow_unverified"}
    if not isinstance(data, dict) or set(data) - allowed or data.get("client") not in ADAPTERS:
        raise bad_parameter("launch", "invalid_registered_profile")
    for key in ("executable_id", "cwd_token"):
        if not isinstance(data.get(key), str) or not data[key] or len(data[key]) > 256:
            raise bad_parameter(key, "registered_identifier_required")
    data.setdefault("argv", [])
    data.setdefault("capture", False)
    data.setdefault("upstreams", {})
    if type(data.get("allow_unverified", False)) is not bool:
        raise bad_parameter("allow_unverified", "boolean_required")
    if type(data["capture"]) is not bool or not isinstance(data["upstreams"], dict):
        raise bad_parameter("launch", "invalid_capture_or_routes")
    return freeze_json(data)


def validate_inspection(spec, item, verified):
    if not isinstance(item, ClientInspection) or item.client != spec["client"] or item.executable_id != spec["executable_id"] or item.cwd_token != spec["cwd_token"]:
        raise AppError("client_config_invalid")
    if (item.client, item.version, item.platform) not in verified and not spec.get("allow_unverified", False):
        raise AppError("client_version_unverified", details={"client": item.client, "version": item.version, "platform": item.platform})
    if item.client == "dsh" and not spec.get("allow_unverified", False) and any(item.dependencies.get(name) != version for name, version in {
            "@deepseek-ai/dsh-llm-deepseek": "0.1.5-rc.2", "@deepseek-ai/dsh-llm-pi-ai": "0.1.5-rc.2",
            "@earendil-works/pi-ai": "0.85.1"}.items()):
        raise AppError("client_version_unverified", details={"client": item.client, "reason": "adapter_dependency_versions_unverified"})
    if not 1 <= len(item.command) <= 2 or not item.cwd.is_absolute() or not item.cwd.is_dir():
        raise AppError("client_config_invalid", details={"reason": "registered_executable_or_cwd_missing"})
    for index, value in enumerate(item.command):
        path = Path(value)
        if not path.is_absolute() or not path.is_file() or path.suffix.lower() in (".cmd", ".bat", ".ps1", ".sh"):
            raise AppError("client_config_invalid", details={"reason": "native_executable_required"})
        if index == 1 and (Path(item.command[0]).stem.lower() != "node" or path.suffix.lower() not in (".js", ".mjs", ".cjs")):
            raise AppError("client_config_invalid", details={"reason": "registered_node_entry_required"})


def digest(item):
    data = {"client": item.client, "version": item.version, "platform": item.platform,
            "command": list(item.command), "cwd": str(item.cwd.resolve()), "config": item.config,
            "environment": item.environment, "config_revision": item.config_revision, "dependencies": item.dependencies}
    return hashlib.sha256(encoded(data).encode("utf-8")).hexdigest()


class LaunchPlanner:
    """Callbacks are app-owned; all optional capture rollback is owner-scoped.

    inspect_client(spec)->ClientInspection; check_target(Line)->warnings;
    register_line(Line)/retire_line(id); private_write(Path,bytes);
    spawn(argv,cwd=Path,env=dict,shell=False)->ProcessHandle. OSError means the
    native spawn definitely created no child; later/uncertain failures must use
    another exception type. Do not return an intermediary as a reliable child.
    begin_capture(line_ids,control)->token; end_capture(token).
    poll_process(handle)->{pid,process_started_at,exited,exit_code,reliable}.
    """
    def __init__(self, root, listen_port, *, inspect_client, check_target, register_line,
                 retire_line, private_write, spawn, poll_process, begin_capture=None,
                 end_capture=None, artifact_event=None, verified=VERIFIED, monotonic=time.monotonic, clock=time.time):
        self.root, self.listen_port = Path(root).resolve(), listen_port
        if type(listen_port) is not int or not 1 <= listen_port <= 65535:
            raise ValueError("Invalid bound service port")
        self.inspect_client, self.check_target = inspect_client, check_target
        self.register_line, self.retire_line, self.private_write = register_line, retire_line, private_write
        self.spawn, self.poll_process = spawn, poll_process
        self.begin_capture, self.end_capture = begin_capture, end_capture
        self.verified, self.monotonic, self.clock = frozenset(verified), monotonic, clock
        self.artifact_event = artifact_event
        self.plans = {}
        self._lock = asyncio.Lock()

    async def prepare(self, spec):
        spec = validate_spec(spec)
        item = await call(self.inspect_client, spec)
        validate_inspection(spec, item, self.verified)
        adapter = ADAPTERS[item.client]
        targets = adapter.inspect(item.config, item.environment)
        if set(spec["upstreams"]) - {target.key for target in targets}:
            raise bad_parameter("upstreams", "unknown_route_key")
        plan_id, launch_id = str(uuid4()), str(uuid4())
        directory = self.root / plan_id
        lines, routes, warnings = [], {}, []
        if spec.get("allow_unverified"):
            warnings.append("client_version_unverified")
        for target in targets:
            # Check both discovered and explicitly chosen targets. Neither may
            # smuggle a current CCWA address back in as an original upstream.
            original = parse_line({"upstream_url": target.upstream_url, "origin_kind": "launch"})
            await call(self.check_target, original)
            address = spec["upstreams"].get(target.key, target.upstream_url)
            line = parse_line({"upstream_url": text(address), "client": item.client, "client_version": item.version,
                               "origin_kind": "launch", "launch_id": launch_id})
            warnings.extend(await call(self.check_target, line))
            lines.append(line)
            routes[target.key] = line.summary(self.listen_port)["proxy_url"]
            if line.base_query_bytes:
                warnings.append("base_query_is_forwarded_by_registered_line")
        overlay = adapter.build(item.config, item.environment, routes, spec["argv"], directory, spec.get("client_profile"))
        if item.platform == "win32" and any(len(value.encode("utf-16-le")) // 2 >= 32767 for value in overlay.environment.values()):
            raise AppError("input_too_large", details={"field": "client_environment"})
        if spec["capture"] and (self.begin_capture is None or self.end_capture is None):
            raise AppError("capability_unavailable")
        for name, content in overlay.files.items():
            if Path(name).name != name or name not in ("settings.json", "overlay.json") or not isinstance(content, bytes) or len(content) > 1048576:
                raise AppError("client_config_invalid")
        plan = LaunchPlan(plan_id, launch_id, spec, item, digest(item), item.command + overlay.argv,
                          immutable_environment(overlay.environment), dict(overlay.files), directory,
                          tuple(lines), tuple(dict.fromkeys([*warnings, *overlay.warnings])),
                          self.clock() + 300, self.monotonic() + 300)
        plan.expected_protocols = {line.line_id: target.protocol for line, target in zip(lines, targets)}
        async with self._lock:
            for key, candidate in tuple(self.plans.items()):
                if candidate.state == "prepared" and self.monotonic() >= candidate.deadline:
                    candidate.state = "expired"
                if candidate.state == "expired":
                    del self.plans[key]
                elif len(self.plans) >= 256 and candidate.state == "exited":
                    del self.plans[key]
            if len(self.plans) >= 256:
                raise AppError("busy")
            if sum(candidate.state == "prepared" for candidate in self.plans.values()) >= 64:
                raise AppError("busy")
            self.plans[plan_id] = plan
        return plan.public()

    async def start(self, plan_id, control):
        async with self._lock:
            plan = self.plans.get(plan_id)
            if plan is None:
                raise AppError("not_found")
            if plan.state.startswith("running_") or plan.state == "exited":
                return plan.record()
            if plan.state != "prepared":
                raise AppError("outcome_unknown" if plan.state == "outcome_unknown" else "busy")
            if self.monotonic() >= plan.deadline:
                plan.state = "expired"
                raise AppError("config_changed", details={"reason": "launch_plan_expired"})
            plan.state = "starting"
        registered, spawn_attempted = [], False
        try:
            current = await call(self.inspect_client, plan.spec)
            validate_inspection(plan.spec, current, self.verified)
            if digest(current) != plan.input_digest:
                raise AppError("config_changed")
            for line in plan.lines:
                await call(self.check_target, line)
                await call(self.register_line, line)
                registered.append(line.line_id)
                plan.active_line_ids.append(line.line_id)
            if plan.files:
                # Only this generated UUID directory is writable by the planner.
                if plan.directory.resolve().parent != self.root:
                    raise AppError("client_config_invalid")
                plan.directory.mkdir(parents=True, exist_ok=False, mode=0o700)
                if self.artifact_event:
                    await call(self.artifact_event, plan, "prepared")
                for name, content in plan.files.items():
                    await call(self.private_write, plan.directory / name, content)
            if plan.spec["capture"]:
                plan.capture_token = await call(self.begin_capture, registered, control)
            environment = dict(plan.inspected.environment) | dict(plan.env_overlay)
            if self.artifact_event and plan.files:
                await call(self.artifact_event, plan, "dispatching")
            spawn_attempted = True
            options = {"terminal_dir": plan.directory} if plan.inspected.platform == "darwin" else {}
            if (plan.inspected.client, plan.inspected.version, plan.inspected.platform) == ("opencode", "2.1.4", "win32"):
                options["opencode_server_command"] = plan.inspected.command
            handle = await call(self.spawn, list(plan.argv), cwd=plan.inspected.cwd, env=environment, shell=False, **options)
            if not isinstance(handle, ProcessHandle) or type(handle.pid) is not int or handle.pid <= 0 or not handle.process_started_at:
                raise AppError("outcome_unknown")
            plan.handle = handle
            if self.artifact_event and plan.files:
                await call(self.artifact_event, plan, "started")
            plan.state = "running_unobserved"
            plan.traffic_deadline = self.monotonic()+120
            return plan.record()
        except BaseException as error:
            # A cancellation or arbitrary executor error after dispatch may have
            # launched a child. Keep its routes and files for explicit review.
            if spawn_attempted and not isinstance(error, OSError):
                plan.state = "outcome_unknown"
                raise AppError("outcome_unknown") from None
            plan.state = "failed"
            await self._cleanup(plan)
            if isinstance(error, OSError):
                raise AppError("client_config_invalid", details={"reason": "launch_io_failed"}) from None
            raise

    def observe(self, line_id, *, user_agent="", path=""):
        for plan in self.plans.values():
            if plan.state.startswith("running_") and line_id in plan.expected_protocols:
                client, version = wire_client(user_agent)
                expected = "claude_code" if plan.inspected.client == "claude" else plan.inspected.client
                versions = {plan.inspected.version}
                if expected == "dsh":
                    versions.add(plan.inspected.dependencies.get("@deepseek-ai/dsh-llm-deepseek"))
                protocol = wire_protocol(path)
                mismatch = (client != "unknown" and (client != expected or version not in versions) or
                            protocol is not None and protocol != plan.expected_protocols[line_id])
                if not mismatch and (client == "unknown" or protocol is None) and plan.state == "running_observed":
                    return None  # Missing evidence on a later auxiliary request does not undo a match.
                plan.observed = {"client": client, "version": version, "protocol": protocol}
                plan.state = "running_mismatch" if mismatch else "running_identity_unknown" if client == "unknown" or protocol is None else "running_observed"
                return plan.record()
        return None

    async def poll(self, plan_id):
        plan = self.plans.get(plan_id)
        if plan is None or plan.handle is None:
            raise AppError("not_found")
        if plan.state == "exited":
            return plan.record()
        if plan.state == "running_unobserved" and self.monotonic() >= plan.traffic_deadline:
            plan.state = "running_no_traffic"
        state = await call(self.poll_process, plan.handle)
        if not plan.handle.reliable_identity or not state.get("reliable") or state.get("pid") != plan.handle.pid or state.get("process_started_at") != plan.handle.process_started_at:
            return plan.record()  # A terminal exiting is not proof its child exited.
        if state.get("exited") is not True:
            return plan.record()
        await self._cleanup(plan)
        plan.exit_code = state.get("exit_code")
        plan.state = "exited"
        return plan.record()

    async def cleanup_failed(self, plan_id):
        plan = self.plans.get(plan_id)
        if plan is None or plan.state != "failed":
            raise AppError("busy")
        await self._cleanup(plan)

    async def _cleanup(self, plan):
        errors = []
        if plan.capture_token is not None:
            try:
                await call(self.end_capture, plan.capture_token)
                plan.capture_token = None
            except Exception as error:
                errors.append(error)
        for line_id in tuple(plan.active_line_ids):
            try:
                await call(self.retire_line, line_id)
                plan.active_line_ids.remove(line_id)
            except Exception as error:
                errors.append(error)
        if not errors:
            self._remove_files(plan)
            if self.artifact_event and plan.files:
                await call(self.artifact_event, plan, "removed")
        else:
            raise AppError("storage_unavailable", details={"reason": "launch_cleanup_incomplete", "failed_items": len(errors)})

    def _remove_files(self, plan):
        if plan.directory.resolve().parent != self.root:
            raise AppError("client_config_invalid")
        for name in plan.files:
            (plan.directory / name).unlink(missing_ok=True)
        if plan.inspected.platform == "darwin":
            (plan.directory / "launch.command").unlink(missing_ok=True)
        if plan.directory.exists():
            plan.directory.rmdir()  # Do not recursively remove unrecognized data.
