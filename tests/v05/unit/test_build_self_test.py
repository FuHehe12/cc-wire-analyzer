"""Local builds must keep version labels consistent and clean up their samples."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import sys
import tempfile
from unittest.mock import patch

import pytest


def build_script():
    script = Path(__file__).resolve().parents[3] / "tools/build/build.py"
    # The standalone script loads local helpers and configures its own stdout.
    with patch.dict(sys.modules), patch.object(sys, "path", sys.path.copy()), redirect_stdout(StringIO()):
        return runpy.run_path(str(script))


@pytest.mark.unit
@pytest.mark.parametrize("old,options,expected", [
    (None, ["--version", "0.0.2", "--no-sync"], None),
    ("0.0.1", ["--from-git", "--no-sync"], None),
    ("0.0.2", ["--version", "0.0.2", "--no-sync"], "0.0.2"),
    ("0.0.1", ["--no-sync"], "0.0.1"),
    (None, ["--no-sync"], "dev"),
    ("0.0.1", ["--version", "0.0.2"], "0.0.2"),
])
def test_local_package_checks_embedded_version_before_build(tmp_path, monkeypatch, capsys, old, options, expected):
    main = build_script()["main"]
    module = main.__globals__
    versions = module["VR"]
    monkeypatch.setitem(module, "ROOT", tmp_path)
    monkeypatch.setattr(versions, "ROOT", tmp_path)
    source = tmp_path / "src" / "_version.py"
    source.parent.mkdir()
    before = f'VERSION = "{old}"\n'.encode() if old else None
    if before:
        source.write_bytes(before)
    calls = []
    monkeypatch.setitem(module, "version_from_git", lambda: "0.0.2")
    monkeypatch.setitem(module, "run_pyinstaller",
                        lambda *, isolated_test: calls.append(versions.mac_info_plist()["CFBundleVersion"]) or 0)
    monkeypatch.setitem(module, "finalize", lambda dist, version: calls.append(version) or [])
    monkeypatch.setattr(sys, "argv", ["build.py", *options])

    result = main()
    if "--no-sync" in options:
        assert (source.read_bytes() if source.exists() else None) == before
    if expected is None:
        assert not calls
        assert result != 0
        error = capsys.readouterr().err
        assert "--no-sync" in error and "0.0.2" in error and (old or "dev") in error
    else:
        assert result == 0
        assert calls == [expected, expected]


@pytest.mark.parametrize("isolated", [False, True])
def test_isolated_spec_arguments_and_output_do_not_mix_with_normal_build(tmp_path, monkeypatch, isolated):
    main = build_script()["main"]
    module = main.__globals__
    monkeypatch.setitem(module, "ROOT", tmp_path)
    monkeypatch.setattr(module["VR"], "read_version", lambda: "dev")
    outputs = []
    monkeypatch.setitem(module, "finalize", lambda dist, version: outputs.append(dist) or [])
    options = ["--isolated-test"] if isolated else []
    monkeypatch.setattr(sys, "argv", ["build.py", "--no-sync", *options])
    with patch.object(module["subprocess"], "call", return_value=0) as call:
        assert main() == 0
    command = call.call_args.args[0]
    expected = [sys.executable, "-m", "PyInstaller", module["SPEC"], "--noconfirm", "--clean"]
    if isolated:
        expected += ["--distpath", "build/isolated-test/dist", "--workpath", "build/isolated-test/work",
                     "--", "--isolated-test"]
    assert command == expected
    assert outputs == [tmp_path / ("build/isolated-test/dist" if isolated else "dist")]


@pytest.mark.unit
def test_build_check_only_cleans_its_own_directory(tmp_path, monkeypatch):
    check = build_script()["self_test"]
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    other = tmp_path / "ccwa_build_other"
    other.mkdir()
    marker = other / "_version.py"
    marker.write_bytes(b"preserve")

    for _ in range(2):
        assert check() == 0
        assert list(tmp_path.iterdir()) == [other]
    with patch.object(Path, "read_text", return_value="invalid"):
        assert check() == 1
    assert list(tmp_path.iterdir()) == [other]
    with patch.object(Path, "read_text", side_effect=OSError("after write")):
        with pytest.raises(OSError, match="after write"):
            check()
    assert list(tmp_path.iterdir()) == [other]
    assert marker.read_bytes() == b"preserve"
