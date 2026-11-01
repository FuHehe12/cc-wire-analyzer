"""Trial folder ownership and immutable executable identity; does not launch an app."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("prepare_trial", ROOT / "tools/build/prepare_trial.py")
trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial)


def test_trial_folder_keeps_binary_identity_and_first_launch_settings(tmp_path, monkeypatch):
    source = tmp_path / "input with spaces.exe"
    source.write_bytes(b"synthetic executable; never run")
    monkeypatch.setattr(trial, "embedded_version", lambda path: "0.5.0-dev+synthetic")
    monkeypatch.setattr(trial, "git_state", lambda: {"head": "fixture", "dirty": True})
    output = tmp_path / "trial with spaces"
    manifest = trial.prepare(source, output)
    assert (output / "ccwa-trial.exe").read_bytes() == source.read_bytes()
    assert manifest["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert manifest["version"] == "0.5.0-dev+synthetic"
    assert json.loads((output / "manifest.json").read_text(encoding="utf-8")) == manifest
    seed = json.loads((output / "settings.seed.json").read_text(encoding="utf-8"))
    assert seed["retention"]["retention_days"] == 0
    assert seed["recording"]["auto_start"] is False
    assert not (output / "runtime").exists(), "Preparation must not start or initialize runtime"
    launcher = (output / "Start-Trial.ps1").read_text(encoding="utf-8-sig")
    assert "[IO.FileMode]::CreateNew" in launcher
    assert "ReparsePoint" in launcher
    assert "CCWA_V05_CLAUDE_SETTINGS" not in launcher
    assert "CCWA_V05_OPENCODE_CONFIG" not in launcher
    assert "ExecutionPolicy" not in (output / "Start-Trial.cmd").read_text()
    originals = {path.name: path.read_bytes() for path in output.iterdir()}
    with pytest.raises(FileExistsError):
        trial.prepare(source, output)
    assert {path.name: path.read_bytes() for path in output.iterdir()} == originals
    assert not list(tmp_path.glob("trial with spaces*/*/settings.json"))


@pytest.mark.skipif(sys.platform != "win32", reason="PE version resources are Windows-specific")
def test_pe_version_reader_reads_a_real_binary_and_refuses_an_unversioned_file(tmp_path):
    version = trial.embedded_version(Path(sys.executable))
    assert version.startswith(f"{sys.version_info.major}.{sys.version_info.minor}.")
    invalid = tmp_path / "unversioned.exe"
    invalid.write_bytes(b"not a PE executable")
    with pytest.raises(ValueError, match="version resource"):
        trial.prepare(invalid, tmp_path / "must-not-exist")
    assert not (tmp_path / "must-not-exist").exists()
