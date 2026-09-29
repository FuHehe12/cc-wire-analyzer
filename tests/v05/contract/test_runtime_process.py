"""A0-01/06/08/09: actual subprocess identity, lifecycle and isolation."""
import json
import os
import socket
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from support.environment import IsolatedEnvironment, reserve_port
from support.processes import run_cli

pytestmark = pytest.mark.contract


def test_ready_runtime_and_discovery_agree(server, isolated_env):
    response = server.request("GET", "/api/runtime")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()["data"]
    assert data["mode"] == "serve"
    assert data["recording_state"] == "stopped"
    assert data["recording_sessions"] == []
    assert data["active_connections"] == data["active_lines"] == data["catalog_revision"] == 0
    guide_response = server.request("GET", "/api/ai-guide")
    guide = guide_response.json()["data"]
    assert len(guide_response.content) <= 8192
    assert "fallback" not in guide["usage"]
    assert all(item.get("summary") and "question_ids" in item for item in guide["operations"])
    assert {item["operation_id"] for item in guide["operations"]} <= set(data["capabilities"])
    assert not any(item["operation_id"].startswith("ui.") for item in guide["operations"])
    from html import unescape
    from ccwa.query.guide import markdown
    for format_name in ("markdown", "html"):
        formatted = server.request("GET", "/api/ai-guide?format="+format_name)
        assert formatted.status_code == 200 and len(formatted.content) <= 8192
        visible = unescape(formatted.text) if format_name == "html" else formatted.text
        assert markdown(guide) in visible
        for item in guide["operations"]:
            assert item["summary"] in visible
            assert all(question in visible for question in item["question_ids"])
    assert {"guide.read", "runtime.get", "recording.start", "recording.stop"} <= set(data["capabilities"])
    assert data["health"]["runtime"]["python_version"] == ".".join(map(str, sys.version_info[:3]))
    assert tuple(map(int, data["health"]["runtime"]["sqlite_version"].split("."))) >= (3, 51, 3)
    runtime = json.loads((isolated_env.home / "runtime.json").read_text())
    for key in ("instance_id", "boot_id", "port", "version", "pid"):
        assert runtime[key] == server.ready[key]
    records = [json.loads(path.read_text()) for path in isolated_env.discovery.glob("*.json")]
    assert len(records) == 1
    assert records[0]["boot_id"] == data["boot_id"]
    assert "credential" not in records[0] and "home" not in records[0]
    assert (isolated_env.home / "catalog.sqlite").is_file()
    assert (isolated_env.home / "artifacts.sqlite").is_file()
    assert not list(isolated_env.home.rglob("raw.sqlite")), "Idle service must not invent captured exchanges"
    assert len(server.stdout_lines) == 1


def test_same_home_attaches_without_becoming_owner(server, serve_factory):
    second = serve_factory(wait=False)
    assert second.process.wait(timeout=8) == 0
    second.finish()
    assert len(second.stdout_lines) == 1
    attached = json.loads(second.stdout_lines[0])
    assert attached["event"] == "attached"
    for key in ("instance_id", "boot_id", "pid", "port"):
        assert attached[key] == server.ready[key]
    assert server.request("GET", "/api/runtime").status_code == 200


def test_owned_lock_without_ready_times_out_and_is_not_stolen(isolated_env, serve_factory):
    # Hold an actual OS lock without importing or mocking the product lock code.
    with (isolated_env.home / "service.lock").open("w+b") as lock:
        lock.write(b"\0")
        lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        start = time.monotonic()
        process = serve_factory(wait=False)
        assert process.process.wait(timeout=9) != 0
        elapsed = time.monotonic() - start
        process.finish()
        assert 4.5 <= elapsed < 9
        assert not process.stdout_lines
        assert json.loads("\n".join(process.stderr_lines))["error"]["code"] == "busy"
        assert not (isolated_env.home / "runtime.json").exists()
    assert serve_factory().request("GET", "/api/runtime").status_code == 200


def test_normal_shutdown_removes_control_and_restarts(server, serve_factory, isolated_env):
    identity = server.ready.copy()
    assert server.finish(graceful=True) == 0
    endings = [json.loads(line) for line in server.stdout_lines if json.loads(line).get("event") == "exit"]
    assert len(endings) == 1
    assert endings[0]["reason"] == "clean"
    assert endings[0]["boot_id"] == identity["boot_id"]
    assert not (isolated_env.home / "control.json").exists()
    assert not list(isolated_env.discovery.glob("*.json"))
    restarted = serve_factory(port=identity["port"])
    assert restarted.ready["instance_id"] == identity["instance_id"]
    assert restarted.ready["boot_id"] != identity["boot_id"]
    assert restarted.request("GET", "/api/runtime").json()["data"]["previous_exit"]["reason"] == "clean"


def test_strong_kill_releases_os_lock_and_rotates_credentials(server, serve_factory):
    old_identity = server.ready.copy()
    old_credential = server.credentials()["credential"]
    session = server.exchange()
    server.finish()
    assert not any(json.loads(line).get("event") == "exit" for line in server.stdout_lines)
    restarted = serve_factory(port=old_identity["port"])
    assert restarted.ready["instance_id"] == old_identity["instance_id"]
    assert restarted.ready["boot_id"] != old_identity["boot_id"]
    assert restarted.credentials()["credential"] != old_credential
    assert restarted.request("GET", "/api/runtime").json()["data"]["previous_exit"]["reason"] == "unclean"
    old_session = restarted.request("POST", "/internal/ui-session/heartbeat", json={},
                                   headers={"X-CCWA-UI-Token": session["ui_token"]})
    assert old_session.status_code == 403


def test_occupied_preference_uses_another_bound_port(serve_factory):
    try:
        default = reserve_port(5055, 5056)
    except RuntimeError:
        default = None
    with reserve_port() as occupied:
        try:
            port = occupied.getsockname()[1]
            server = serve_factory(port=port)
            assert server.ready["port"] != port
            assert 5150 <= server.ready["port"] <= 5249
        finally:
            if default:
                default.close()


def test_all_candidates_busy_exits_without_ready(serve_factory, isolated_env):
    sockets = []
    try:
        for port in (5055, *range(5150, 5250)):
            try:
                sockets.append(reserve_port(port, port + 1))
            except RuntimeError:
                pass  # Another owner already occupies this candidate; never touch it.
        process = serve_factory(wait=False, port=5150)
        assert process.process.wait(timeout=10) != 0
        process.finish()
        assert [json.loads(line)["event"] for line in process.stdout_lines] == ["exit"]
        assert json.loads(process.stdout_lines[0])["reason"] == "startup_failed"
        assert not (isolated_env.home / "runtime.json").exists()
        assert not list(isolated_env.discovery.glob("*.json"))
    finally:
        for sock in sockets:
            sock.close()


@pytest.mark.parametrize("old", [False, True], ids=["new", "legacy"])
def test_new_and_old_help_use_their_own_entry(isolated_env, old):
    before = set(isolated_env.home.rglob("*"))
    result = run_cli(isolated_env, "--help", old=old)
    assert result.returncode == 0, result.stderr
    assert ("CC Wire Analyzer" in result.stdout and "serve" in result.stdout) if old else "usage:" in result.stdout.lower()
    if not old:
        assert set(isolated_env.home.rglob("*")) == before
        assert not list(isolated_env.discovery.iterdir())
    isolated_env.assert_untouched()


def test_http_guide_and_cli_help_share_the_registry(server, isolated_env):
    http_help = server.request("GET", "/api/ai-guide").json()["data"]
    command = run_cli(isolated_env, "help", "--json")
    assert command.returncode == 0, command.stderr
    assert json.loads(command.stdout) == http_help
    text = json.dumps(http_help)
    assert "guide.read" in text and "runtime.get" in text
    assert "recording.start" in text
    queried = run_cli(isolated_env, "query", "runtime.get")
    assert queried.returncode == 0, queried.stderr
    assert json.loads(queried.stdout)["data"]["boot_id"] == server.ready["boot_id"]
    topic = run_cli(isolated_env, "query", "guide.read", "--param", "topic=runtime.get")
    assert topic.returncode == 0, topic.stderr
    expected = server.request("GET", "/api/ai-guide", params={"topic": "runtime.get"}).json()["data"]
    assert json.loads(topic.stdout)["data"] == expected


@pytest.mark.parametrize("format_,mime", [("html", "text/html"), ("markdown", "text/markdown")])
def test_runtime_rendering_mime_matches_requested_format(server, format_, mime):
    response = server.request("GET", "/api/runtime", params={"format": format_})
    assert response.status_code == 200
    assert response.headers["content-type"].split(";", 1)[0] == mime
    assert server.ready["boot_id"] in response.text
    if format_ == "html":
        assert "<html" in response.text.lower() or "<article" in response.text.lower()


def test_no_fabricated_future_routes_or_ui_cli_writes(server, isolated_env):
    empty = server.request("GET", "/api/steps")
    assert empty.status_code == 200
    assert empty.json()["data"]["items"] == []
    assert server.request("GET", "/api/future-unregistered-operation").status_code == 404
    assert server.request("POST", "/api/recording/start", json={}).status_code == 400
    denied = run_cli(isolated_env, "invoke", "ui.storage.delete")
    assert denied.returncode != 0 and not denied.stdout
    assert json.loads(denied.stderr)["error"]["code"] == "capability_required"


@pytest.mark.parametrize("field", ["boot_id", "pid"])
def test_valid_format_forged_discovery_identity_is_offline(server, isolated_env, field):
    forged = {key: value for key, value in server.ready.items() if key != "event"}
    forged[field] = str(uuid4()) if field == "boot_id" else server.ready["pid"] + 1
    (isolated_env.discovery / "forged-fixture.json").write_text(json.dumps(forged), encoding="utf-8")
    result = run_cli(isolated_env, "instances")
    assert result.returncode == 0, result.stderr
    records = json.loads(result.stdout)
    assert len(records) == 2
    assert [row["online"] for row in records if row[field] == forged[field]] == [False]
    assert [row["online"] for row in records if row[field] == server.ready[field]] == [True]


def test_different_homes_share_discovery_without_sharing_ownership(server, isolated_env, serve_factory):
    second = IsolatedEnvironment.create(isolated_env.root / "second-instance")
    second.env["CCWA_V05_DISCOVERY_HOME"] = str(isolated_env.discovery)
    # Both homes and the shared discovery directory belong to this test's root.
    second.root = isolated_env.root
    other = serve_factory(isolated=second)
    assert other.ready["instance_id"] != server.ready["instance_id"]
    assert other.ready["pid"] != server.ready["pid"]
    assert other.ready["port"] != server.ready["port"]
    for environment in (isolated_env, second):
        result = run_cli(environment, "instances")
        assert result.returncode == 0, result.stderr
        records = json.loads(result.stdout)
        assert len(records) == 2 and all(row["online"] for row in records)
        assert {row["instance_id"] for row in records} == {server.ready["instance_id"], other.ready["instance_id"]}
    second.assert_untouched()
