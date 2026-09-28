"""User config access policy is independent from private backup policy."""
import json
import sys

import pytest

from ccwa.app.files import HomeLock, current_user_sid, write_bytes, write_user_config
from ccwa.launch.takeover import Takeover
from ccwa.launch.upstream_history import UpstreamHistory, revision
from support.permissions import permissions


def test_history_restore_preserves_access_policy_and_private_backups(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"env":{"ANTHROPIC_BASE_URL":"https://first.example"},"keep":1}')
    if sys.platform != "win32":
        path.chmod(0o640)
    original_permissions = permissions(path)
    sid = current_user_sid()
    private = lambda path, data: write_bytes(path, data, sid)
    guard = Takeover(path, tmp_path / "lease", "boot", (), lock_factory=HomeLock,
        private_write=private, replace_config=lambda path, data: write_user_config(path, data, sid),
        target_check=lambda address: None, restore_check=lambda address: None)
    history = UpstreamHistory(guard, tmp_path / "history", write=private, clock=lambda: "now")
    history.observe()
    selected = history.public()[0]["history_id"]
    path.write_text('{"env":{"ANTHROPIC_BASE_URL":"https://second.example"},"keep":2}')
    assert history.restore(selected, revision(path.read_bytes()))["status"] == "restored"
    assert json.loads(path.read_bytes()) == {"env": {"ANTHROPIC_BASE_URL": "https://first.example"}, "keep": 2}
    assert permissions(path) == original_permissions
    backup = next(history.root.glob("restore-*.json"))
    assert permissions(backup) != original_permissions


def test_permission_preservation_failure_keeps_original(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_bytes(b"original")
    def denied(temporary, target):
        raise PermissionError("cannot preserve permissions")
    monkeypatch.setattr("ccwa.app.file_permissions.replace_user_file", denied)
    with pytest.raises(PermissionError):
        write_user_config(path, b"replacement", current_user_sid())
    assert path.read_bytes() == b"original"
    assert not list(tmp_path.glob(".ccwa-*.tmp"))
def test_private_metadata_replacement_tolerates_a_brief_windows_reader(tmp_path):
    import sys
    if sys.platform != "win32":
        pytest.skip("Windows file sharing semantics")
    import threading
    from ccwa.app.files import write_json, current_user_sid
    path = tmp_path/"install-state.json"
    sid = current_user_sid()
    write_json(path, {"phase":"prepared"}, sid)
    held = path.open("rb")
    release = threading.Timer(.15, held.close)
    release.start()
    try:
        write_json(path, {"phase":"starting_gui"}, sid)
        assert json.loads(path.read_text())["phase"] == "starting_gui"
    finally:
        release.join()
        held.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing semantics")
def test_private_metadata_permanent_share_conflict_keeps_old_bytes(tmp_path):
    from ccwa.app.files import write_json
    path = tmp_path/"install-state.json"
    sid = current_user_sid()
    write_json(path, {"phase":"prepared"}, sid)
    original = path.read_bytes()
    with path.open("rb"):
        with pytest.raises(PermissionError):
            write_json(path, {"phase":"starting_gui"}, sid)
    assert path.read_bytes() == original
    assert not list(tmp_path.glob(".ccwa-*.tmp"))
