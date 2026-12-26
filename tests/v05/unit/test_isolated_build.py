"""A test bundle must not start in an ordinary user's environment."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from ccwa import entry
from ccwa.app import desktop_update, update_helper
from ccwa.app.config import load_config

ROOT = Path(__file__).resolve().parents[3]
PATHS = ("CCWA_V05_HOME", "CCWA_V05_DISCOVERY_HOME", "CCWA_V05_CLAUDE_SETTINGS",
         "CCWA_V05_OPENCODE_CONFIG", "CCWA_V05_DSH_CONFIG")
TEST_ROOT = "CCWA_V05_TEST_ROOT"


def start(env, arguments=()):
    calls = []
    def capture(argv):
        calls.append((list(argv), dict(os.environ)))
        return 0

    with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", ["test-package", *arguments]), \
            patch.object(entry, "main", capture), patch.object(Path, "home", side_effect=AssertionError("default home")), \
            pytest.raises(SystemExit) as result:
        runpy.run_path(str(ROOT / "tools/build/isolated_main.py"), run_name="__main__")
    return result.value.code, calls


@pytest.mark.parametrize("arguments", [[], ["serve"], ["--ccwa-update-helper", "synthetic", "1"],
                                      ["--ccwa-update-helper", "synthetic", "1", "--worker"]])
def test_direct_start_without_isolation_exits_before_program(arguments):
    with patch.object(tempfile, "gettempdir", side_effect=AssertionError("default temp")):
        assert start({}, arguments) == (2, [])


@pytest.mark.parametrize("name", [TEST_ROOT, *PATHS])
@pytest.mark.parametrize("invalid", ["absent", "empty", "relative", "parent", "sibling"])
def test_invalid_startup_paths_never_reach_program(isolated_env, name, invalid):
    env = isolated_env.env.copy()
    root = isolated_env.root
    assert env[TEST_ROOT] == str(root)
    if invalid == "absent":
        del env[name]
    else:
        env[name] = {"empty": "", "relative": "data", "parent": str(root / ".." / "escaped"),
                     "sibling": str(root.with_name(root.name + "-other"))}[invalid]
    assert start(env) == (2, [])
    assert not (root / "user" / ".cc-wire-analyzer-v05").exists()


def test_system_temporary_directory_cannot_be_the_test_root(isolated_env):
    assert start(isolated_env.env | {TEST_ROOT: tempfile.gettempdir()}) == (2, [])


@pytest.mark.parametrize("args", [["serve", "--test-root", "other"], ["serve", "--test-root=other"]])
def test_service_cannot_replace_the_declared_root(isolated_env, args):
    assert start(isolated_env.env, args) == (2, [])


def test_existing_sibling_and_redirected_directory_are_rejected(isolated_env, tmp_path):
    env = isolated_env.env
    root = isolated_env.root
    outside = tmp_path / "other"
    outside.mkdir()
    assert start(env | {TEST_ROOT: str(outside)}) == (2, [])
    link = root / "link"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                       capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        link.symlink_to(outside, target_is_directory=True)
    try:
        assert start(env | {"CCWA_V05_HOME": str(link / "data")}) == (2, [])
        assert start(env | {TEST_ROOT: str(link)}) == (2, [])
        assert not list(outside.iterdir())
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


def test_valid_service_is_confined_and_gui_receives_isolated_defaults(isolated_env):
    env = {name: isolated_env.env[name] for name in (TEST_ROOT, *PATHS)}
    for arguments in ([], ["serve", "--started-by", "desktop"], ["--ccwa-update-helper", "synthetic", "1"]):
        code, calls = start(env, arguments)
        assert code == 0 and len(calls) == 1
        argv, received = calls[0]
        assert all(received[key] == value for key, value in env.items())
        if arguments[:1] == ["serve"]:
            assert argv == [*arguments, "--test-mode", "--test-root", str(isolated_env.root)]
        else:
            assert argv == arguments
        for name in ("HOME", "USERPROFILE", "CCWA_HOME", "CCWA_V04_HOME", "XDG_CONFIG_HOME",
                     "CLAUDE_CONFIG_DIR", "OPENCODE_CONFIG", "DSH_HOME"):
            assert Path(received[name]).is_relative_to(isolated_env.root)


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_copied_helper_service_gui_and_rollback_preserve_guard(isolated_env, platform):
    root = isolated_env.root
    env = isolated_env.env
    config = load_config(env, user_home=root/"user", temp_home=root.parent)
    journal = SimpleNamespace(root=root, target=root/"program", current=root/"test.app",
                              ticket="synthetic", plan={"platform": platform, "boot_id": "old"})
    native = desktop_update.NativeInstall(config, journal)

    class Intercepted(Exception):
        pass

    def launch(action, parent_env):
        with patch.dict(os.environ, parent_env, clear=True), \
                patch.object(subprocess, "Popen", side_effect=Intercepted) as popen, \
                patch.object(update_helper, "helper_path", return_value=root/"helper"), \
                patch.object(desktop_update, "discover_current", return_value=None), \
                patch.object(desktop_update, "acquire_service"), \
                patch.object(sys, "frozen", True, create=True), pytest.raises(Intercepted):
            action()
        command = popen.call_args.args[0]
        child_env = popen.call_args.kwargs["env"]
        args = command[1:]
        if command[0] == "/usr/bin/open":
            assert command[:3] == ["/usr/bin/open", "-n", str(journal.current)]
            assert all(option == "--env" for option in command[3::2])
            child_env = dict(pair.split("=", 1) for pair in command[4::2])
            args = []
        assert all(child_env[name] == env[name] for name in (TEST_ROOT, *PATHS))
        assert start(child_env, args)[0] == 0
        assert start(child_env | {TEST_ROOT: ""}, args) == (2, [])
        return child_env

    supervisor = launch(lambda: update_helper.launch_helper(config, journal, 1), env)
    worker = launch(lambda: update_helper.launch_helper(config, journal, 1, worker=True), supervisor)
    for restoring in (False, True):
        launch(lambda: native.start_service("0.0.1", restoring=restoring), worker)
        launch(native.start_gui, worker)


@pytest.mark.parametrize("spec", ["build.spec", "build-mac.spec"])
@pytest.mark.parametrize("isolated", [False, True])
def test_spec_selects_guard_only_for_dedicated_package(spec, isolated, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"tools/build"))
    import package_inputs
    from PyInstaller.utils import hooks

    class StopAnalysis(Exception):
        pass

    def analysis(scripts, **options):
        assert scripts == ["tools/build/isolated_main.py" if isolated else "src/main.py"]
        raise StopAnalysis

    monkeypatch.setattr(package_inputs, "payload", lambda root: ([], []))
    monkeypatch.setattr(hooks, "collect_submodules", lambda module: [])
    monkeypatch.setattr(sys, "argv", [spec, "--isolated-test"] if isolated else [spec])
    with pytest.raises(StopAnalysis):
        runpy.run_path(str(ROOT/spec), init_globals={"SPECPATH": str(ROOT), "Analysis": analysis})
