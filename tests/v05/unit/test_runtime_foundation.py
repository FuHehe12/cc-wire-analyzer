"""Path isolation, boot-scoped capability and runtime gates."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from ccwa.app import services
from ccwa.app.auth import ControlSessions
from ccwa.app.config import load_config
from ccwa.app.discovery import valid_record
from ccwa.app.resources import load_resources
from ccwa.core.errors import AppError


def configuration(root: Path) -> dict[str, str]:
    return {"CCWA_V05_HOME": str(root / "v05"),
            "CCWA_V05_DISCOVERY_HOME": str(root / "discovery"),
            "CCWA_V05_CLAUDE_SETTINGS": str(root / "clients/claude.json"),
            "CCWA_V05_OPENCODE_CONFIG": str(root / "clients/opencode.json"),
            "CCWA_V05_DSH_CONFIG": str(root / "clients/dsh.json"),
            "CCWA_V04_HOME": str(root / "legacy"),
            "CCWA_HOME": str(root / "legacy")}


def test_a004_test_mode_resolves_all_paths_without_creating_them(tmp_path):
    root = tmp_path / "isolated"
    result = load_config(configuration(root), user_home=tmp_path / "user", temp_home=tmp_path,
                         test_mode=True, test_root=str(root))
    assert result.home == root / "v05"
    assert not root.exists()


@pytest.mark.parametrize("field", ["CCWA_V05_HOME", "CCWA_V05_DISCOVERY_HOME",
                                   "CCWA_V05_CLAUDE_SETTINGS", "CCWA_V05_OPENCODE_CONFIG", "CCWA_V05_DSH_CONFIG"])
@pytest.mark.parametrize("shape", ["sibling", "traversal", "missing"])
def test_a004_test_mode_rejects_any_escaped_or_missing_path(tmp_path, field, shape):
    root = tmp_path / "isolated"
    env = configuration(root)
    if shape == "missing":
        del env[field]
    else:
        env[field] = str(tmp_path / "isolated-other" if shape == "sibling" else root / "../outside")
    with pytest.raises(AppError) as caught:
        load_config(env, user_home=tmp_path / "user", temp_home=tmp_path,
                    test_mode=True, test_root=str(root))
    assert caught.value.code == "bad_parameter"
    assert not root.exists()


def test_a004_system_temp_itself_and_non_test_root_are_rejected(tmp_path):
    for enabled, root in ((True, tmp_path), (False, tmp_path / "isolated")):
        with pytest.raises(AppError):
            load_config(configuration(root), user_home=tmp_path / "user", temp_home=tmp_path,
                        test_mode=enabled, test_root=str(root))


@pytest.mark.parametrize("key", ["CCWA_V05_HOME", "CCWA_V05_DISCOVERY_HOME"])
def test_a008_old_home_and_descendants_never_receive_new_runtime_files(tmp_path, key):
    env = configuration(tmp_path)
    for candidate in (tmp_path / "legacy", tmp_path / "legacy/child"):
        env[key] = str(candidate)
        with pytest.raises(AppError) as caught:
            load_config(env, user_home=tmp_path / "user", temp_home=tmp_path)
        assert caught.value.details["reason"] == "legacy_directory"


def test_a008_old_environment_does_not_redirect_new_default_home(tmp_path):
    result = load_config({"CCWA_HOME": str(tmp_path / "legacy")},
                         user_home=tmp_path / "user", temp_home=tmp_path)
    assert result.home == tmp_path / "user/.cc-wire-analyzer-v05"


@pytest.mark.parametrize("relative", ["v05/port.json", "v05/instance.json", "v05/future/settings.json",
                                     "discovery/record.json"])
def test_a008_runtime_writes_cannot_overwrite_protected_client_file(tmp_path, relative):
    env = configuration(tmp_path)
    client = tmp_path / relative
    client.parent.mkdir(parents=True, exist_ok=True)
    client.write_bytes(b"synthetic client configuration sentinel")
    env["CCWA_V05_CLAUDE_SETTINGS"] = str(client)
    with pytest.raises(AppError) as caught:
        load_config(env, user_home=tmp_path / "user", temp_home=tmp_path)
    assert caught.value.details["reason"] == "client_inside_runtime_directory"
    assert client.read_bytes() == b"synthetic client configuration sentinel"


@pytest.mark.parametrize("value", [True, 0, 1023, 65536, -1])
def test_a001_invalid_port_rejected_before_start(tmp_path, value):
    with pytest.raises(AppError):
        load_config(configuration(tmp_path), user_home=tmp_path / "user", temp_home=tmp_path, port=value)


@pytest.mark.parametrize("platform,option", [
    ("darwin", "SO_REUSEADDR"), ("linux", "SO_REUSEADDR"), ("win32", "SO_EXCLUSIVEADDRUSE"),
])
def test_bind_sets_platform_option_before_listening(tmp_path, monkeypatch, platform, option):
    config = load_config(configuration(tmp_path), user_home=tmp_path / "user", temp_home=tmp_path, port=5100)
    sockets = Mock()
    monkeypatch.setattr(services, "socket", sockets)
    monkeypatch.setattr(services, "sys", SimpleNamespace(platform=platform))
    listener = services.Services(config, Mock())._bind()
    expected = (sockets.SOL_SOCKET, getattr(sockets, option), 1)
    listener.setsockopt.assert_called_once_with(*expected)
    assert listener.method_calls[:2] == [call.setsockopt(*expected), call.bind(("127.0.0.1", 5100))]


def test_posix_port_reservation_owns_a_listener_even_after_time_wait(monkeypatch):
    from support import environment

    sockets = Mock()
    owner = sockets.socket.return_value
    def bind(address):
        if not owner.setsockopt.called:
            raise OSError(48, "TIME_WAIT")
    owner.bind.side_effect = bind
    monkeypatch.setattr(environment, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(environment, "socket", sockets)
    assert environment.reserve_port(5055, 5056) is owner
    owner.setsockopt.assert_called_once_with(sockets.SOL_SOCKET, sockets.SO_REUSEADDR, 1)
    owner.bind.assert_called_once_with(("127.0.0.1", 5055))
    owner.listen.assert_called_once()


def test_a004_sessions_expire_on_monotonic_time_and_detach_is_idempotent():
    wall = [1000.0]
    elapsed = [50.0]
    revisions = []
    sessions = ControlSessions("instance", "boot", "credential", lambda: revisions.append(1),
                               clock=lambda: wall[0], monotonic=lambda: elapsed[0])
    session = sessions.exchange({"instance_id": "instance", "boot_id": "boot", "credential": "credential"})
    token = session["ui_token"]
    elapsed[0] += 10
    sessions.heartbeat(token)
    wall[0] -= 500  # Wall-clock rollback cannot extend the lease.
    elapsed[0] += 21
    with pytest.raises(AppError) as caught:
        sessions.require(token)
    assert caught.value.code == "capability_required"
    new = sessions.exchange({"instance_id": "instance", "boot_id": "boot", "credential": "credential"})
    detached = sessions.detach(new["ui_token"])
    assert sessions.detach(new["ui_token"]) == detached
    with pytest.raises(AppError):
        sessions.heartbeat(new["ui_token"])
    assert revisions


@pytest.mark.parametrize("field,value", [("instance_id", "other"), ("boot_id", "other"),
                                         ("credential", "wrong"), ("credential", "错误凭据"),
                                         ("credential", chr(0xD800)),
                                         ("credential", None)])
def test_a004_incorrect_credentials_always_rejected(field, value):
    sessions = ControlSessions("instance", "boot", "credential", lambda: None)
    body = {"instance_id": "instance", "boot_id": "boot", "credential": "credential"}
    body[field] = value
    with pytest.raises(AppError) as caught:
        sessions.exchange(body)
    assert caught.value.code == "capability_required"
    assert sessions.sessions == {}


def test_a004_renewed_control_object_cannot_accept_old_tokens():
    old = ControlSessions("instance", "boot1", "credential1", lambda: None)
    token = old.exchange({"instance_id": "instance", "boot_id": "boot1", "credential": "credential1"})["ui_token"]
    restarted = ControlSessions("instance", "boot2", "credential2", lambda: None)
    with pytest.raises(AppError):
        restarted.require(token)


def test_a009_sqlite_threshold_is_enforced_in_product_entry(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 51, 2))
    with pytest.raises(AppError) as caught:
        load_resources(tmp_path / "missing.py")
    assert caught.value.code == "storage_unavailable"


def test_a009_single_version_source_is_read_as_literal_not_executed(tmp_path):
    version_file = tmp_path / "_version.py"
    version_file.write_text("VERSION = '0.5.0-test'\nraise RuntimeError('must not execute')\n", encoding="utf-8")
    assert load_resources(version_file).version == "0.5.0-test"


@pytest.mark.parametrize("record", [None, [], {}, {"instance_id": "../bad", "boot_id": "a", "pid": 1, "port": 5150}])
def test_a008_malformed_discovery_record_is_not_a_network_destination(record):
    assert valid_record(record) is False
