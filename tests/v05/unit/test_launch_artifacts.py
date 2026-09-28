"""Real owned process exit, service-object restart, and changed files."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4
import pytest
from ccwa.app.launch_artifacts import LaunchArtifacts
from ccwa.launch.plans import ProcessHandle


@pytest.mark.parametrize("change", [False, True])
def test_restart_keeps_live_client_then_reaps_only_unchanged_private_files(tmp_path, monkeypatch, change):
    monkeypatch.setattr("ccwa.app.launch_artifacts.write_json", lambda path, data, sid: path.write_text(json.dumps(data)))
    root = tmp_path / "launches"
    directory = root / str(uuid4())
    directory.mkdir(parents=True)
    files = {"settings.json": b'{"synthetic":"private"}'}
    plan = SimpleNamespace(plan_id=directory.name, files=files)
    artifacts = LaunchArtifacts(root, None)
    artifacts.event(plan, "prepared")
    (directory / "settings.json").write_bytes(files["settings.json"])
    artifacts.event(plan, "dispatching")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    try:
        plan.handle = ProcessHandle(child.pid, "owned", child, True)
        artifacts.event(plan, "started")
        restarted = LaunchArtifacts(root, None)
        assert restarted.reap() == 0 and directory.exists()
        if change:
            (directory / "settings.json").write_bytes(b"foreign edit")
    finally:
        child.terminate()
        child.wait(timeout=10)
    assert restarted.reap() == int(change)
    assert directory.exists() == change
    if change:
        assert (directory / "settings.json").read_bytes() == b"foreign edit"
    else:
        assert not (root / (directory.name + ".json")).exists()


def test_uncertain_dispatch_and_unknown_files_are_retained(tmp_path, monkeypatch):
    monkeypatch.setattr("ccwa.app.launch_artifacts.write_json", lambda path, data, sid: path.write_text(json.dumps(data)))
    directory = tmp_path / str(uuid4()); directory.mkdir()
    plan = SimpleNamespace(plan_id=directory.name, files={"settings.json": b"{}"})
    artifacts = LaunchArtifacts(tmp_path, None)
    artifacts.event(plan, "prepared")
    (directory / "settings.json").write_bytes(b"{}")
    artifacts.event(plan, "dispatching")
    assert artifacts.reap() == 1 and directory.exists()
    path = tmp_path / (directory.name + ".json")
    state = json.loads(path.read_text()); state["phase"] = "exited"; path.write_text(json.dumps(state))
    (directory / "unowned.txt").write_bytes(b"preserve")
    assert artifacts.reap() == 1 and (directory / "unowned.txt").exists()
