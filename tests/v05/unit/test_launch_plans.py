"""CON-01: isolated plans and fake executables, never real client launches."""
import asyncio
from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from ccwa.core.errors import AppError
from ccwa.launch.adapters import claude, opencode, dsh
from ccwa.launch.plans import ClientInspection, LaunchPlanner, ProcessHandle
from ccwa.proxy.routes import Routes


def run(awaitable):
    return asyncio.run(awaitable)


@contextmanager
def error_code(code):
    with pytest.raises(AppError) as caught:
        yield
    assert caught.value.code == code


def configs(client):
    if client == "claude":
        return {"env": {"ANTHROPIC_BASE_URL": "https://upstream.test/a%2Fb?k=1&k=2", "ANTHROPIC_AUTH_TOKEN": "synthetic-token"}, "permissions": {"allow": ["Read"]}}
    if client == "opencode":
        return {"model": "same-provider/same-model", "mcp": {"keep": {"type": "local", "command": ["echo"]}}, "provider": {"same-provider": {"npm": "@ai-sdk/openai", "options": {"baseURL": "https://upstream.test/v1", "apiKey": "synthetic-token"}, "models": {"same-model": {"options": {"transport": "websocket", "temperature": 0.4}}}}}}
    return {"profile": "my-work", "entries": [{"id": "settings", "name": "@deepseek-ai/dsh-settings-file", "config": {"watch": True}},
        {"id": "chat", "name": "@deepseek-ai/dsh-llm-deepseek", "config": {"maxTokens": 1234}},
        {"id": "pi", "name": "@deepseek-ai/dsh-llm-pi-ai", "config": {"providers": {"mine": {"api": "openai-responses", "baseURL": "https://upstream.test/v1", "apiKeyEnv": "FAKE_KEY", "models": [{"id": "preserved"}]}}}},
        {"id": "search", "name": "@deepseek-ai/dsh-web-search-deepseek"}, {"id": "tools", "name": "unrelated-tools", "config": {"enabled": True}}],
        "settings": {"llm-deepseek": {"baseURL": "https://different.test", "reasoningEffort": "high"}, "other": {"keep": True}}}


@pytest.fixture
def factory(tmp_path, isolated_env):
    executable = tmp_path / "fake-native.exe"
    executable.write_bytes(b"synthetic executable: only injected fake spawn uses this")
    selected = {}
    seen = {"spawn": [], "begin": [], "end": [], "checked": []}
    routes = Routes()
    now = [10.0]
    version = {"claude": "2.1.280", "opencode": "2.0.15", "dsh": "0.1.5-rc.1"}

    def make(client="claude", **overrides):
        selected["value"] = ClientInspection(client, version[client], "win32", "installed-client", "chosen-dir", (str(executable),), tmp_path, configs(client), isolated_env.env, "config-v1")
        if client == "dsh":
            selected["value"] = replace(selected["value"], dependencies={"@deepseek-ai/dsh-llm-deepseek": "0.1.5-rc.2", "@deepseek-ai/dsh-llm-pi-ai": "0.1.5-rc.2", "@earendil-works/pi-ai": "0.85.1"})
        def inspect(spec):
            return selected["value"]
        def check(line):
            seen["checked"].append(line)
            if line.host == "127.0.0.1" and line.port == 5150:
                raise AppError("self_target")
            return ()
        def spawn(argv, **options):
            seen["spawn"].append((argv, options))
            return ProcessHandle(123, "2026-09-27T00:00:00Z", None, True)
        def begin(ids, control):
            seen["begin"].append((ids, control))
            return "owned-recording"
        def end(token):
            seen["end"].append(token)
        kwargs = {"inspect_client": inspect, "check_target": check, "register_line": routes.register,
                  "retire_line": routes.retire, "private_write": lambda path, data: path.write_bytes(data),
                  "spawn": spawn, "begin_capture": begin, "end_capture": end,
                  "poll_process": lambda handle: {"pid": 123, "process_started_at": handle.process_started_at, "exited": True, "exit_code": 0, "reliable": True},
                  "monotonic": lambda: now[0], "clock": lambda: 1000.0}
        kwargs.update(overrides)
        planner = LaunchPlanner(tmp_path / "owned-launches", 5150, **kwargs)
        spec = {"client": client, "executable_id": "installed-client", "cwd_token": "chosen-dir", "capture": True}
        return planner, spec
    return make, selected, seen, routes, now


@pytest.mark.parametrize("client", ["claude", "opencode", "dsh"])
def test_start_preserves_environment_routes_and_global_configuration(factory, client):
    make, selected, seen, routes, _ = factory
    planner, spec = make(client)
    original = json.dumps(configs(client), sort_keys=True)
    preview = run(planner.prepare(spec))
    assert routes.lines == {}, "drafts cannot create externally usable routes"
    assert "synthetic-token" not in json.dumps(preview)
    assert "k=1" not in json.dumps(preview)
    assert "synthetic-token" not in repr(planner.plans[preview["plan_id"]])
    record = run(planner.start(preview["plan_id"], "ui-owner"))
    assert record["state"] == "running_unobserved"
    assert run(planner.start(preview["plan_id"], "ui-owner")) == record
    assert len(seen["spawn"]) == 1
    argv, options = seen["spawn"][0]
    assert options["shell"] is False and options["env"]["HOME"] == selected["value"].environment["HOME"]
    assert seen["begin"][0][1] == "ui-owner"
    assert planner.observe("unknown") is None
    assert planner.observe(record["line_ids"][0], user_agent={"claude":"claude-cli/2.1.280", "opencode":"opencode/2.0.15", "dsh":"dsh/0.1.5-rc.1"}[client], path="/v1/messages" if client=="claude" else "/v1/responses" if client=="opencode" else "/v1/chat/completions")["state"] == "running_observed"
    assert json.dumps(configs(client), sort_keys=True) == original
    assert all(line.origin_kind == "launch" for line in routes.lines.values())
    assert run(planner.poll(preview["plan_id"]))["state"] == "exited"
    assert seen["end"] == ["owned-recording"]
    assert all(line.state == "released" for line in routes.lines.values())


def test_claude_overlay_changes_only_address_and_preserves_subscription_choice(tmp_path):
    overlay = claude.build(configs("claude"), {"ANTHROPIC_API_KEY": "synthetic"}, {"claude": "http://127.0.0.1/r/one/provider"}, [], tmp_path)
    assert json.loads(overlay.argv[1]) == {"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1/r/one/provider"}}
    assert overlay.environment == {} and overlay.files == {}


def test_opencode_standalone_preserves_provider_model_tools_and_forces_responses_http(tmp_path):
    original = configs("opencode")
    overlay = opencode.build(original, {}, {"same-provider": "http://127.0.0.1/r/one/api.deepseek.com/v1"}, [], tmp_path)
    value = json.loads(overlay.environment["OPENCODE_CONFIG_CONTENT"])
    assert overlay.argv == ("--standalone",)
    assert value["model"] == original["model"] and value["mcp"] == original["mcp"]
    provider = value["provider"]["same-provider"]
    assert provider["options"]["transport"] == "http"
    assert provider["models"]["same-model"]["options"] == {"transport": "http", "temperature": 0.4, "baseURL": "http://127.0.0.1/r/one/api.deepseek.com/v1"}
    assert original["provider"]["same-provider"]["models"]["same-model"]["options"]["transport"] == "websocket"


@pytest.mark.parametrize("version,platform,enabled", [
    ("2.1.4", "win32", True), ("2.0.15", "win32", False),
    ("2.1.5", "win32", False), ("2.1.4", "darwin", False),
])
def test_private_server_startup_compatibility_is_exactly_version_and_platform_scoped(factory, version, platform, enabled):
    make, selected, seen, _, _ = factory
    planner, spec = make("opencode")
    selected["value"] = replace(selected["value"], version=version, platform=platform)
    preview = run(planner.prepare(spec | {"allow_unverified": True, "argv": ["--continue", "--session", "kept-session"]}))
    run(planner.start(preview["plan_id"], "owner"))
    argv, options = seen["spawn"][0]
    assert argv[1:] == ["--standalone", "--continue", "--session", "kept-session"]
    assert options.get("opencode_server_command") == (selected["value"].command if enabled else None)
    assert options["env"]["HOME"] == selected["value"].environment["HOME"]


def test_dsh_full_row_patch_and_private_settings_do_not_lose_tools_or_user_fields(tmp_path):
    value = configs("dsh")
    targets = dsh.inspect(value, {})
    assert next(target for target in targets if target.key == "chat").upstream_url == "https://different.test"
    routes = {target.key: f"http://127.0.0.1/r/id/{index}" for index, target in enumerate(targets)}
    overlay = dsh.build(value, {}, routes, [], tmp_path)
    patches = {row["id"]: row["config"] for row in json.loads(overlay.files["overlay.json"])}
    settings = json.loads(overlay.files["settings.json"])
    assert overlay.argv[:2] == ("--profile", "my-work")
    assert "tools" not in patches
    assert patches["chat"] == {"maxTokens": 1234, "baseURL": routes["chat"], "reasoningEffort": "high"}
    assert settings["llm-deepseek"] == patches["chat"] and settings["other"] == {"keep": True}
    assert patches["pi"]["providers"]["mine"]["models"] == [{"id": "preserved"}]
    assert patches["settings"] == {"watch": True, "path": str(tmp_path / "settings.json")}


@pytest.mark.parametrize("client,args", [("claude", ["--settings", "evil"]), ("opencode", ["--attach", "evil"]), ("dsh", ["--patch", "evil"]), ("claude", ["--resume", "x;calc"]), ("opencode", ["run", "task"]), ("dsh", ["--profile", "headless"])])
def test_user_arguments_cannot_override_routing_or_be_shell_fragments(factory, client, args):
    make, _, seen, routes, _ = factory
    planner, spec = make(client)
    with error_code("bad_parameter"):
        run(planner.prepare(spec | {"argv": args}))
    assert not routes.lines and not seen["spawn"]


@pytest.mark.parametrize("change", [{"version": "9.9.9"}, {"platform": "darwin"}])
def test_unverified_version_and_platform_fail_before_any_route_or_write(factory, change):
    make, selected, seen, routes, _ = factory
    planner, spec = make()
    selected["value"] = replace(selected["value"], **change)
    with error_code("client_version_unverified"):
        run(planner.prepare(spec))
    assert not routes.lines and not seen["spawn"]


def test_unverified_version_can_be_explicitly_acknowledged_without_relaxing_config_guard(factory):
    make, selected, seen, routes, _ = factory
    planner, spec = make()
    selected["value"] = replace(selected["value"], version="9.9.9")
    preview = run(planner.prepare(spec | {"allow_unverified": True}))
    assert "client_version_unverified" in preview["warnings"]
    assert not routes.lines and not seen["spawn"]
    selected["value"] = replace(selected["value"], config_revision="changed")
    with error_code("config_changed"):
        run(planner.start(preview["plan_id"], "owner"))
    fresh = run(planner.prepare(spec | {"allow_unverified": True}))
    assert run(planner.start(fresh["plan_id"], "owner"))["state"] == "running_unobserved"


def test_unobserved_launch_times_out_honestly_and_late_traffic_can_still_verify(factory):
    make, _, _, routes, now = factory
    planner, spec = make(poll_process=lambda handle: {"pid": handle.pid, "process_started_at": handle.process_started_at, "exited": False, "reliable": True})
    preview = run(planner.prepare(spec))
    record = run(planner.start(preview["plan_id"], "owner"))
    now[0] += 121
    assert run(planner.poll(preview["plan_id"]))["state"] == "running_no_traffic"
    assert all(line.state == "active" for line in routes.lines.values())
    assert planner.observe(record["line_ids"][0], user_agent="claude-cli/2.1.280", path="/v1/messages")["state"] == "running_observed"


def test_traffic_identity_and_protocol_mismatches_are_not_claimed_as_verified(factory):
    make, _, _, _, _ = factory
    planner, spec = make()
    preview = run(planner.prepare(spec))
    record = run(planner.start(preview["plan_id"], "owner"))
    line_id = record["line_ids"][0]
    assert planner.observe(line_id, user_agent="opencode/2.0.15", path="/v1/chat/completions")["state"] == "running_mismatch"
    assert planner.observe(line_id, user_agent="unknown", path="/v1/messages")["state"] == "running_identity_unknown"
    assert planner.observe(line_id, user_agent="claude-cli/9.9.9", path="/v1/messages")["state"] == "running_mismatch"
    assert planner.observe(line_id, user_agent="claude-cli/2.1.280", path="/v1/messages")["state"] == "running_observed"
    assert planner.observe(line_id, user_agent="", path="/auxiliary") is None
    assert planner.plans[preview["plan_id"]].state == "running_observed"


def test_plan_expiry_config_revision_and_self_target_are_rechecked(factory):
    make, selected, _, routes, now = factory
    planner, spec = make()
    preview = run(planner.prepare(spec)); now[0] += 301
    with error_code("config_changed"):
        run(planner.start(preview["plan_id"], "owner"))
    preview = run(planner.prepare(spec))
    selected["value"] = replace(selected["value"], config_revision="changed-with-same-mtime")
    with error_code("config_changed"):
        run(planner.start(preview["plan_id"], "owner"))
    with error_code("self_target"):
        run(planner.prepare(spec | {"upstreams": {"claude": "http://127.0.0.1:5150"}}))
    assert not routes.lines


def test_unknown_process_identity_keeps_relay_and_pid_reuse_cannot_release(factory):
    make, _, _, routes, _ = factory
    planner, spec = make(poll_process=lambda handle: {"pid": handle.pid, "process_started_at": "different", "exited": True, "reliable": True})
    preview = run(planner.prepare(spec)); run(planner.start(preview["plan_id"], "owner"))
    assert run(planner.poll(preview["plan_id"]))["state"] == "running_unobserved"
    assert all(line.state == "active" for line in routes.lines.values())


def test_known_spawn_failure_rolls_back_but_uncertain_outcome_keeps_lines(factory):
    make, _, seen, routes, _ = factory
    def fail(*args, **kwargs):
        raise OSError("synthetic spawn failed")
    planner, spec = make(spawn=fail)
    preview = run(planner.prepare(spec))
    with error_code("client_config_invalid"):
        run(planner.start(preview["plan_id"], "owner"))
    assert seen["end"] == ["owned-recording"]
    assert all(line.state == "released" for line in routes.lines.values())
    def unknown(*args, **kwargs):
        raise RuntimeError("executor lost contact after dispatch")
    planner, spec = make(spawn=unknown)
    preview = run(planner.prepare(spec))
    with error_code("outcome_unknown"):
        run(planner.start(preview["plan_id"], "owner"))
    assert any(line.state == "active" for line in routes.lines.values())


def test_cleanup_retries_only_remaining_lines_after_one_retirement_failed(factory):
    make, _, _, routes, _ = factory
    failed = [True]; attempts = []
    def retire(line_id):
        attempts.append(line_id)
        if failed[0]:
            failed[0] = False
            raise AppError("busy")
        routes.retire(line_id)
    planner, spec = make("dsh", retire_line=retire)
    preview = run(planner.prepare(spec)); run(planner.start(preview["plan_id"], "owner"))
    with error_code("storage_unavailable"):
        run(planner.poll(preview["plan_id"]))
    assert len(attempts) == 3
    assert run(planner.poll(preview["plan_id"]))["state"] == "exited"
    assert len(attempts) == 4


def test_fake_node_client_receives_actual_argv_and_isolated_environment(factory, tmp_path):
    make, selected, _, _, _ = factory
    node = shutil.which("node")
    assert node is not None, "Node is the registered frontend test dependency"
    fake = tmp_path / "fake-client.mjs"
    fake.write_text("import fs from 'node:fs'; fs.writeFileSync('received.json', JSON.stringify({argv:process.argv.slice(2),home:process.env.HOME,marker:process.env.CCWA_FAKE_MARKER}));", encoding="utf-8")
    def spawn(argv, **options):
        if sys.platform == "win32":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        child = subprocess.Popen(argv, **options, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = child.communicate(timeout=10)
        assert child.returncode == 0, stderr
        return ProcessHandle(child.pid, "2026-09-27T00:00:00Z", child, True)
    planner, spec = make(spawn=spawn)
    current = selected["value"]
    selected["value"] = replace(current, command=(str(Path(node).resolve()), str(fake)), environment=dict(current.environment) | {"CCWA_FAKE_MARKER": "synthetic-only"})
    preview = run(planner.prepare(spec)); run(planner.start(preview["plan_id"], "owner"))
    received = json.loads((tmp_path / "received.json").read_text())
    assert received["argv"][0] == "--settings" and received["marker"] == "synthetic-only"
    assert received["home"] == current.environment["HOME"]


def test_dsh_dependency_change_and_windows_environment_limit_are_not_silent(factory):
    make, selected, _, routes, _ = factory
    planner, spec = make("dsh")
    selected["value"] = replace(selected["value"], dependencies={})
    with error_code("client_version_unverified"):
        run(planner.prepare(spec))
    planner, spec = make("opencode")
    value = configs("opencode") | {"oversized_context": "x" * 40000}
    selected["value"] = replace(selected["value"], config=value)
    with error_code("input_too_large"):
        run(planner.prepare(spec))
    assert not routes.lines


def test_launch_files_have_durable_ownership_before_dispatch(factory):
    events = []
    make, _, _, _, _ = factory
    planner, spec = make("dsh", artifact_event=lambda plan, event: events.append(event))
    preview = run(planner.prepare(spec))
    run(planner.start(preview["plan_id"], "ui-owner"))
    assert events == ["prepared", "dispatching", "started"]
    run(planner.poll(preview["plan_id"]))
    assert events[-1] == "removed"
