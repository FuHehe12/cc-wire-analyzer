"""Production console launch on Windows; macOS command construction is separate."""
import json
import os
from pathlib import Path
import sys
import time

import pytest

from ccwa.app.client_process import spawn, poll


@pytest.mark.skipif(sys.platform != "win32", reason="Actual Windows console API")
def test_production_spawn_creates_console_and_preserves_literal_arguments(tmp_path):
    output = tmp_path/"child-result.json"
    script = "import ctypes,json,os,sys,time;from pathlib import Path;Path(sys.argv[1]).write_text(json.dumps({'console':bool(ctypes.windll.kernel32.GetConsoleWindow()),'args':sys.argv[2:],'marker':os.environ['CCWA_CONSOLE_MARKER']}));time.sleep(.5)"
    literal = 'spaces & % ! ; 中文 " quote'
    handle = spawn([sys.executable, "-c", script, str(output), literal], cwd=tmp_path,
                   env=os.environ | {"CCWA_CONSOLE_MARKER": "synthetic"})
    try:
        deadline = time.monotonic()+8
        while time.monotonic() < deadline and not poll(handle)["exited"]:
            time.sleep(.05)
        assert poll(handle)["exit_code"] == 0
        assert handle.reliable_identity
        assert json.loads(output.read_text()) == {"console": True, "args": [literal], "marker": "synthetic"}
    finally:
        if handle.opaque.poll() is None:
            handle.opaque.terminate()
            handle.opaque.wait(timeout=3)


def test_macos_terminal_bootstrap_never_places_secrets_in_open_arguments(tmp_path, monkeypatch):
    import ccwa.app.client_process as module
    calls = []
    class Opener:
        pid = 123
        def poll(self):
            return 0
    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setattr(module.subprocess, "Popen", lambda argv, **kwargs: calls.append((argv, kwargs)) or Opener())
    directory = tmp_path/"owned-launch"
    handle = spawn(["/Applications/synthetic client", "a'$(touch nope)"], cwd=tmp_path,
                   env={"SYNTHETIC_SECRET": "a'$(touch nope)\nsecret"}, terminal_dir=directory)
    assert calls[0][0][:3] == ["/usr/bin/open", "-a", "Terminal"]
    script_path = Path(calls[0][0][3])
    assert script_path.parent == directory
    assert "SYNTHETIC_SECRET" not in repr(calls)
    content = script_path.read_text(encoding="utf-8")
    assert "/usr/bin/env -i /bin/sh" in content
    assert "export SYNTHETIC_SECRET=" in content and "'\"'\"'" in content
    assert not handle.reliable_identity
    assert poll(handle)["reliable"] is False
