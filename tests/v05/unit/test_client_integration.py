"""Registered identities, read-only client inputs, local restore and owner cleanup."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ccwa.app.client_discovery import ClientDiscovery, PACKAGES
from ccwa.app.client_inputs import ClientInputs, read_config
from ccwa.app.clients import Clients
from ccwa.app.directories import Directories
from ccwa.app.files import HomeLock
from ccwa.app.recording import Recording
from ccwa.app.runtime import Runtime
from ccwa.app.resources import Resources
from ccwa.core.errors import AppError
from ccwa.launch.health import claude_health
from ccwa.launch.plans import ProcessHandle
from ccwa.launch.takeover import Takeover
from ccwa.launch.upstream_history import UpstreamHistory, revision
from ccwa.proxy.routes import Routes, parse_line


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr("ccwa.app.directories.write_json", lambda path, data, sid: path.write_text(json.dumps(data), encoding="utf-8"))
    monkeypatch.setattr("ccwa.app.clients.write_bytes", lambda path, data, sid: path.write_bytes(data))
    appdata, work, home = (tmp_path/name for name in ("appdata", "project", "ccwa"))
    work.mkdir(); home.mkdir()
    package, entry = PACKAGES["claude"]
    root = appdata / "npm" / "node_modules" / package
    (root / entry).parent.mkdir(parents=True)
    (root / entry).write_bytes(b"only injected fake spawner uses this binary")
    (root / "package.json").write_text(json.dumps({"name": package, "version": "2.1.280"}))
    config_path = tmp_path / "settings.json"
    config_path.write_bytes(b'{\r\n  "permissions": {"allow": ["Read"]},\r\n  "env": {"ANTHROPIC_BASE_URL":"http://127.0.0.1:61234", "ANTHROPIC_AUTH_TOKEN":"synthetic-key"}\r\n}\r\n')
    config = SimpleNamespace(home=home, test_root=tmp_path, test_mode=True,
        claude_settings=config_path, opencode_config=tmp_path / "opencode.json", dsh_config=tmp_path / "dsh.json")
    env = {"APPDATA": str(appdata), "PATH": "", "PRESERVED": "yes"}
    directories = Directories(home, None, test_root=tmp_path)
    chosen = directories.enroll(work)
    discovery = ClientDiscovery(env, tmp_path, platform="win32", test_root=tmp_path)
    return config, env, directories, chosen, discovery


def test_discovery_directory_and_effective_config_are_registered_and_readonly(setup):
    config, env, directories, chosen, discovery = setup
    before = config.claude_settings.read_bytes()
    detected = discovery.detect()
    assert set(detected) == {"claude"} and detected["claude"].public()["verified"]
    assert "path" not in json.dumps(directories.public())
    spec = {"client": "claude", "executable_id": detected["claude"].executable_id, "cwd_token": chosen["cwd_token"]}
    item = ClientInputs(config, discovery, directories).inspect(spec)
    assert item.environment == env
    assert item.config["env"]["ANTHROPIC_AUTH_TOKEN"] == "synthetic-key"
    with pytest.raises(AppError):
        ClientInputs(config, discovery, directories).inspect(spec | {"cwd_token": str(config.home)})
    with pytest.raises(AppError):
        ClientInputs(config, discovery, directories).inspect(spec | {"executable_id": "arbitrary.exe"})
    assert config.claude_settings.read_bytes() == before


def test_jsonc_preserves_strings_comments_and_rejects_duplicate_keys(tmp_path):
    path = tmp_path / "opencode.jsonc"
    path.write_text('{/*comment*/"url":"https://example.test/a//b", "text":"comma,}", // line\n "values":[1,],}', encoding="utf-8")
    assert read_config(path, jsonc=True) == {"url": "https://example.test/a//b", "text": "comma,}", "values": [1]}
    path.write_text('{"a":1,"a":2}')
    with pytest.raises(AppError):
        read_config(path, jsonc=True)


def test_health_never_claims_credentials_verified_or_leaks_them():
    report = claude_health({"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:5150", "ANTHROPIC_AUTH_TOKEN": "private"}},
        {}, [("localhost", 5150)], revision="test", checked_at="now")
    assert report["findings"][0]["code"] == "self_target"
    assert report["coverage"]["authentication"] == "unknown"
    assert "private" not in json.dumps(report)
    local = claude_health({"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:6000"}}, {},
        [("localhost", 5150)], revision="test", checked_at="now")
    assert local["findings"][0]["code"] == "loopback_upstream"
    assert not any(row["severity"] == "error" for row in local["findings"])


def test_history_namespace_restore_preserves_unrelated_bytes_and_checks_revision(setup):
    config, *_ = setup
    def check(address):
        if address == "http://127.0.0.1:5150":
            raise AppError("self_target")
    guard = Takeover(config.claude_settings, config.home/"takeover", "boot", (),
        lock_factory=HomeLock, private_write=lambda path, data: path.write_bytes(data), target_check=check,
        restore_check=check)
    history = UpstreamHistory(guard, config.home/"history", write=lambda path, data: path.write_bytes(data), clock=lambda: "now")
    original = config.claude_settings.read_bytes()
    history.observe()
    assert "synthetic-key" not in json.dumps(history.public())
    selected = history.public()[0]["history_id"]
    modified = original.replace(b"synthetic-key", b"changed-key").replace(b'"Read"', b'"Write"')
    config.claude_settings.write_bytes(modified)
    with pytest.raises(AppError) as error:
        history.restore(selected, revision(original))
    assert error.value.code == "config_changed" and config.claude_settings.read_bytes() == modified
    result = history.restore(selected, revision(modified))
    assert result["changed_fields"] == ["ANTHROPIC_AUTH_TOKEN"]
    assert config.claude_settings.read_bytes() == original.replace(b'"Read"', b'"Write"')
    assert len(list(history.root.glob("restore-*.json"))) == 1
    config.claude_settings.write_bytes(b'{"env":{"ANTHROPIC_BASE_URL":"http://127.0.0.1:5150"}}')
    with pytest.raises(AppError) as error:
        history.observe()
    assert error.value.code == "self_target" and len(history.public()) == 1


def test_registered_launch_observation_and_exit_only_stop_its_own_recording(setup):
    config, env, directories, chosen, discovery = setup
    async def scenario():
        runtime = Runtime(str(uuid4()), Resources("test", "3", "3"), "serve", None)
        runtime.port = 5150
        routes = Routes()
        recording = Recording(runtime, routes)
        selected = discovery.detect()["claude"]
        profile = {"profile_id": str(uuid4()), "client": "claude", "executable_id": selected.executable_id,
            "cwd_token": chosen["cwd_token"], "argv": [], "capture": True, "upstreams": {}, "client_profile": None}
        capture = SimpleNamespace(config=config, runtime=runtime, sid=None, guard=None,
            routes=routes, recording=recording, line_specs={}, listeners=lambda: [("127.0.0.1", 5150)],
            settings=SimpleNamespace(view=lambda: {"client_profiles": [profile]}))
        async def save():
            return None
        capture._save_lines = save
        async def check_line(line):
            from ccwa.proxy.guards import check_target
            return await check_target(line,capture.listeners())
        capture.check_line = check_line
        spawned = []
        def spawn(argv, **kwargs):
            spawned.append((argv, kwargs))
            return ProcessHandle(123, "known-time", None, True)
        clients = Clients(capture, environ=env, user_home=config.test_root, spawner=spawn,
            poller=lambda handle: {"pid": 123, "process_started_at": "known-time", "exited": True, "exit_code": 0, "reliable": True})
        other = routes.register(parse_line({"upstream_url": "http://127.0.0.1:61235"}))
        recording.start({"mode": "manual", "line_ids": [other.line_id], "expected_runtime_revision": runtime.revision}, "same-owner")
        prepared = await clients.execute("ui.clients.prepare", {"_body": {"profile_id": profile["profile_id"]}})
        record = await clients.execute("ui.clients.start", {"_body": {"plan_id": prepared["plan_id"], "expected_runtime_revision": runtime.revision},
            "_context": {"owner": "same-owner"}})
        assert record["state"] == "running_unobserved" and len(recording.active()) == 2
        assert spawned[0][1]["shell"] is False and spawned[0][1]["env"] == env
        clients.observe(record["line_ids"][0], user_agent="claude-cli/2.1.280", path="/v1/messages")
        assert clients.planner.plans[prepared["plan_id"]].state == "running_observed"
        await clients.maintain()
        assert clients.planner.plans[prepared["plan_id"]].state == "exited"
        assert [item["line_ids"] for item in recording.active()] == [[other.line_id]]
    asyncio.run(scenario())


def test_cleanup_and_observation_errors_clear_only_their_own_failure(setup):
    config, env, _, _, _ = setup
    runtime = SimpleNamespace(port=5210, changed=lambda: None)
    capture = SimpleNamespace(runtime=runtime, config=config, sid=None, guard=None, check_line=lambda _: None)
    clients = Clients(capture, environ=env, user_home=config.test_root)
    clients.last_reap = -100
    clients.artifacts.reap = lambda: 1
    clients._error(("poll", "one"), "busy")
    clients._error(("poll", "two"), "storage_unavailable")
    def fail(*args):
        raise ValueError()
    clients.planner.observe = fail
    clients.observe("a")
    clients.observe("b")
    asyncio.run(clients.maintain())
    clients.planner.observe = lambda line: None
    clients.observe("a")
    assert clients.last_error == "storage_unavailable"
    assert clients.errors == ["busy", "storage_unavailable", "client_observation_failed", "launch_cleanup_unresolved"]
    clients.observe("b")
    clients._error(("poll", "two"))
    clients.last_reap = -100
    clients.artifacts.reap = lambda: 0
    asyncio.run(clients.maintain())
    assert clients.errors == ["busy"] and clients.last_error == "busy"
