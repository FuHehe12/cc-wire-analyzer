"""Single-field edits, external changes, durable restore failures and locks."""
import json
from pathlib import Path

import pytest

from ccwa.app.files import HomeLock
from ccwa.core.errors import AppError
from ccwa.launch.config_patch import MISSING, field_value, patch_field
from ccwa.launch.takeover import Takeover


def test_patch_keeps_unrelated_bytes_and_crlf():
    original = b'{\r\n  "other": [ 1,  2 ],\r\n  "env": { "ANTHROPIC_BASE_URL" : "https://old", "SECRET": "hidden" }\r\n}\r\n'
    patched = patch_field(original, ("env", "ANTHROPIC_BASE_URL"), "https://old", "http://127.0.0.1:6000/r/x")
    assert patched == original.replace(b'"https://old"', b'"http://127.0.0.1:6000/r/x"')
    assert patch_field(patched, ("env", "ANTHROPIC_BASE_URL"), "http://127.0.0.1:6000/r/x", "https://old") == original


@pytest.mark.parametrize("original", [b"{}\n", b'{"env":{}}', b'{"env":{"x":1}}', b'{\r\n "a": 1\r\n}'])
def test_insert_and_remove_absent_field_preserves_other_values(original):
    updated = patch_field(original, ("env", "ANTHROPIC_BASE_URL"), MISSING, "https://new")
    assert field_value(updated) == "https://new"
    removed = patch_field(updated, ("env", "ANTHROPIC_BASE_URL"), "https://new", MISSING)
    assert field_value(removed) is MISSING
    assert json.loads(removed).get("a") == json.loads(original).get("a")


def guard(tmp_path, root="one", writer=None):
    path = tmp_path / "client" / "settings.json"
    path.parent.mkdir(exist_ok=True)
    if not path.exists():
        path.write_bytes(b'{"env":{"ANTHROPIC_BASE_URL":"https://old"},"keep":1}\n')
    def write(target, data):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return Takeover(path, tmp_path / root, "boot", [tmp_path / "legacy"],
                    lock_factory=HomeLock, private_write=writer or write,
                    target_check=lambda target: None, restore_check=lambda target: None)


def test_release_does_not_overwrite_external_unrelated_changes(tmp_path):
    subject = guard(tmp_path)
    subject.acquire("http://127.0.0.1:6000/r/x", "owner", "recording")
    subject.path.write_bytes(subject.path.read_bytes().replace(b'"keep":1', b'"keep":123'))
    assert subject.release()["status"] == "restored"
    assert json.loads(subject.path.read_bytes())["keep"] == 123
    assert field_value(subject.path.read_bytes()) == "https://old"
    assert not (subject.root / "lease.json").exists()


def test_external_address_always_wins_even_same_mtime(tmp_path):
    import os
    subject = guard(tmp_path)
    subject.acquire("http://127.0.0.1:6000/r/x", "owner", "recording")
    stamp = subject.path.stat()
    raw = subject.path.read_bytes().replace(b'http://127.0.0.1:6000/r/x', b'https://new')
    subject.path.write_bytes(raw)
    os.utime(subject.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert subject.inspect_external_change()[1]["status"] == "external_change"
    assert subject.path.read_bytes() == raw


def test_restore_failure_keeps_marker_for_restart(tmp_path):
    blocked = False
    def write(path, data):
        if blocked and path.name == "settings.json":
            raise PermissionError("fixture")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    subject = guard(tmp_path, writer=write)
    subject.acquire("http://127.0.0.1:6000/r/x", "owner", "recording")
    blocked = True
    assert subject.release()["status"] == "retry_required"
    assert json.loads((subject.root / "lease.json").read_bytes())["state"] == "restore_pending"
    subject.lock.close()
    subject.lock = None
    restarted = guard(tmp_path)
    assert restarted.recover()["status"] == "restored"
    assert field_value(restarted.path.read_bytes()) == "https://old"


def test_two_homes_cannot_take_over_same_config(tmp_path):
    first, second = guard(tmp_path, "one"), guard(tmp_path, "two")
    first.acquire("http://127.0.0.1:6000/r/x", "owner", "recording")
    try:
        with pytest.raises(AppError) as result:
            second.acquire("http://127.0.0.1:6001/r/y", "another", "another")
        assert result.value.code == "takeover_conflict"
    finally:
        first.release()


def test_legacy_owner_is_not_modified(tmp_path):
    subject = guard(tmp_path)
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    marker = legacy / ".patched"
    marker.write_text('{"listen":"https://old","original":"https://original"}')
    original = subject.path.read_bytes()
    with pytest.raises(AppError) as result:
        subject.acquire("http://127.0.0.1:6000/r/x", "owner", "recording")
    assert result.value.code == "takeover_conflict"
    assert subject.path.read_bytes() == original and marker.exists()


def test_duplicate_config_keys_rejected_before_edit():
    with pytest.raises(AppError):
        patch_field(b'{"env":{},"env":{}}', ("env", "ANTHROPIC_BASE_URL"), MISSING, "https://new")


def test_restore_original_domain_is_offline_but_still_rejects_self_target(tmp_path):
    from ccwa.proxy.guards import inspect_target
    from ccwa.proxy.routes import parse_line
    subject = guard(tmp_path)
    subject.restore_check = lambda address: inspect_target(parse_line({"upstream_url": address}),
                                                          [("127.0.0.1", 6000)])
    subject.acquire("http://127.0.0.1:6000/r/x", "owner", "recording")
    def unavailable(address):
        raise AppError("upstream_unavailable")
    subject.target_check = unavailable  # DNS became unavailable after takeover.
    try:
        assert subject.release()["status"] == "restored"
        assert field_value(subject.path.read_bytes()) == "https://old"
        subject.target_check = lambda address: None
        subject.acquire("http://127.0.0.1:6000/r/x", "owner", "recording")
        subject.lease["original_value"] = "http://localhost:6000"
        result = subject.release()
        assert result["status"] == "retry_required" and result["error"] == "self_target"
    finally:
        if subject.lock:
            subject.lock.close()

@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("external", ["none", "unrelated", "formatting"])
def test_absent_config_is_removed_only_when_owned_and_unchanged(tmp_path, restart, external):
    subject = guard(tmp_path)
    subject.path.unlink()
    subject.acquire("http://127.0.0.1:6000/r/x", "owner", "recording")
    if external == "unrelated":
        data = json.loads(subject.path.read_bytes())
        data["theme"] = "user-change"
        subject.path.write_text(json.dumps(data))
    elif external == "formatting":
        subject.path.write_bytes(b"  "+subject.path.read_bytes())
    if restart:
        subject.lock.close()
        subject.lock = None
        subject.lease = None
        result = subject.recover()
    else:
        result = subject.release()
    assert result["status"] == "restored"
    if external == "none":
        assert not subject.path.exists()
    else:
        assert subject.path.exists()
        if external == "unrelated":
            assert json.loads(subject.path.read_bytes())["theme"] == "user-change"
        assert field_value(subject.path.read_bytes()) is MISSING


@pytest.mark.parametrize("damage", ["deep", "missing", "bad_boolean", "duplicate", "not_object"])
def test_malformed_recovery_cannot_take_ownership_or_leak_lock(tmp_path, damage):
    first = guard(tmp_path)
    first.acquire("http://127.0.0.1:6000/r/test", "owner", "recording")
    first.lock.close()
    marker = first.root / "lease.json"
    before, valid = first.path.read_bytes(), marker.read_bytes()
    broken = dict(first.lease)
    broken.pop("patched_value")
    bad = {"deep": "["*3000+"]"*3000, "missing": json.dumps(broken),
           "bad_boolean": json.dumps(first.lease | {"original_present": "no"}),
           "duplicate": '{"patched_value":"other",'+valid.decode()[1:], "not_object": "[]"}
    marker.write_text(bad[damage])
    restarted = guard(tmp_path)
    with pytest.raises(AppError) as caught:
        restarted.recover()
    assert caught.value.code == "client_config_invalid"
    assert first.path.read_bytes() == before and marker.read_text() == bad[damage]
    assert restarted.lock is None and restarted.lease is None
    marker.write_bytes(valid)
    assert guard(tmp_path).recover()["status"] == "restored"
    assert restarted.recover()["status"] == "already_restored"


def test_marker_removed_before_lock_is_not_applied_again(tmp_path, monkeypatch):
    first = guard(tmp_path)
    first.acquire("http://127.0.0.1:6000/r/test", "owner", "recording")
    second = guard(tmp_path)
    lock = second._lock
    def after_release():
        assert first.release()["status"] == "restored"
        return lock()
    monkeypatch.setattr(second, "_lock", after_release)
    assert second.recover()["status"] == "already_restored"
    assert second.lock is None and field_value(second.path.read_bytes()) == "https://old"
