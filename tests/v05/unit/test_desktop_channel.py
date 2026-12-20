"""The state signal carries only an ID. The native page owns the request."""
import json
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest
from webview.state import State
from webview.util import get_js_dir, js_bridge_call

from ccwa.app import desktop_update
from ccwa.app.desktop import DesktopBridge
from ccwa.app.desktop_session import DesktopSession


def channel(request, *, dirty=False):
    session = DesktopSession(SimpleNamespace(), {"port": 5999})
    session.session = {"ui_token": "synthetic-only", "control_session_id": "owner"}
    bridge = DesktopBridge(session)
    url = session.origin+"/v05/?desktop=1"
    calls = []
    def run(script):
        assert "eval(" not in script and "new Function" not in script
        if "__CCWA_HAS_UNSAVED_CHANGES__" in script:
            calls.append("draft")
            return json.dumps({"dirty": dirty, "lang": "zh"})
        assert url in script and "location" in script
        if ".take(" in script:
            calls.append("read")
            return json.dumps(request)
        assert ".reply(" in script
        calls.append(script)
    window = SimpleNamespace(get_current_url=lambda: url, run_js=run, destroy=lambda: calls.append("destroy"))
    window.state = State(window)
    bridge._window = window
    return bridge, window, calls


def test_installed_webview_dispatches_only_a_signal_without_generated_api():
    bridge, window, calls = channel(["bootstrap"])
    done = threading.Event()
    window.state += bridge._request
    window.state += lambda *args: done.set()
    identity = str(uuid4())
    js_bridge_call(window, "pywebviewStateUpdate", {"key": "ccwaRequest", "value": identity}, "ignored")
    assert done.wait(2)
    assert window.state == {"ccwaRequest": identity}
    assert len(calls) == 2 and calls[0] == "read"
    assert identity in calls[1] and "synthetic-only" in calls[1]


@pytest.mark.parametrize("platform", ["cocoa", "edgechromium"])
def test_installed_scripts_bootstrap_without_dynamic_code(tmp_path, platform):
    """Run both platform message formats with the library's actual JS, without a GUI."""
    bridge, window, _ = channel(["bootstrap"])
    identity = str(uuid4())
    scripts = []
    run = window.run_js

    def record(script):
        scripts.append(script)
        return run(script)

    window.run_js = record
    bridge._request("change", "ccwaRequest", identity)
    take, reply = scripts
    js = Path(get_js_dir())
    app = Path(__file__).resolve().parents[3] / "src/static/v05/services/bootstrap.mjs"
    probe = tmp_path / "bridge.mjs"
    probe.write_text("""
import assert from 'node:assert/strict';
import {loadUiBootstrap} from '%s';
globalThis.Window = class extends EventTarget {};
globalThis.Node = class {};
globalThis.window = globalThis;
const events = new EventTarget();
for (const key of ['addEventListener','removeEventListener','dispatchEvent'])
  globalThis[key] = events[key].bind(events);
globalThis.location = new URL('%s#/settings');
const sent = [];
globalThis.webkit = {messageHandlers:{jsBridge:{postMessage:raw => sent.push(JSON.parse(raw))}}};
globalThis.chrome = {webview:{postMessage:([funcName,raw]) => sent.push({funcName,params:JSON.parse(raw)})}};
crypto.randomUUID = () => '%s';
const result = loadUiBootstrap();
%s
%s
%s
await Promise.resolve();
assert.equal(sent.length, 1);
assert.equal(sent[0].funcName, 'pywebviewStateUpdate');
assert.deepEqual(sent[0].params, {key:'ccwaRequest',value:'%s'});
assert.equal((%s), '["bootstrap"]');
%s;
assert.deepEqual(await result, {ui_token:'synthetic-only',control_session_id:'owner'});
assert.deepEqual(Object.keys(pywebview.state), ['ccwaRequest']);
assert.throws(() => Function('return 1'), EvalError);
""" % (app.as_uri(), window.get_current_url(), identity,
       (js / "api.js").read_text(encoding="utf-8") % dict(token="token", uid="test", platform=platform, js_api_endpoint=""),
       (js / "state.js").read_text(encoding="utf-8") % dict(state="{}"),
       (js / "finish.js").read_text(encoding="utf-8") % dict(functions="[]"),
       identity, take, reply), encoding="utf-8")
    subprocess.run(["node", "--disallow-code-generation-from-strings", str(probe)],
                   cwd=tmp_path, check=True, timeout=15)


def test_invalid_events_foreign_page_and_unlisted_methods_never_dispatch():
    bridge, window, calls = channel(["_closed"])
    bridge._session.close = lambda: calls.append("unexpected")
    identity = str(uuid4())
    for event in (("delete", "ccwaRequest", identity), ("change", "other", identity),
                  ("change", "ccwaRequest", '");bad()'), ("change", "ccwaRequest", [])):
        bridge._request(*event)
    assert not calls
    bridge._request("change", "ccwaRequest", identity)
    assert len(calls) == 2 and "false" in calls[1] and "unexpected" not in calls
    calls.clear()
    window.get_current_url = lambda: "http://127.0.0.1:6000/v05/?desktop=1"
    bridge._request("change", "ccwaRequest", identity)
    assert not calls


def test_navigation_during_call_drops_reply():
    bridge, window, calls = channel(["bootstrap"])
    url = window.get_current_url()
    window.get_current_url = lambda: url if not calls else "https://outside.invalid/"
    bridge._request("change", "ccwaRequest", str(uuid4()))
    assert calls == ["read"]


@pytest.mark.parametrize("dirty", [False, True, None])
def test_window_handoff_finishes_reply_before_destroy_and_blocks_unknown_drafts(monkeypatch, dirty):
    args = {"download_id": str(uuid4()), "expected_runtime_revision": 3}
    bridge, window, calls = channel(["install_update", args], dirty=dirty)
    def apply(session, received):
        assert session is bridge._session and received == args
        calls.append("apply")
        return {"scheduled": True}
    monkeypatch.setattr(desktop_update, "apply", apply)
    bridge._request("change", "ccwaRequest", str(uuid4()))
    if dirty is False:
        assert calls[:3] == ["read", "draft", "apply"]
        assert '"scheduled"' in calls[3] and calls[4:] == ["destroy"]
        assert bridge._closing() is True
        session = bridge._session
        session._post = lambda action: pytest.fail(f"Old service already draining: {action}")
        bridge._closed()
        assert session.detached and session.stop.is_set() and session.session is None
    else:
        assert calls[:2] == ["read", "draft"] and len(calls) == 3
        assert "unsaved_changes" in calls[2] and not bridge._update_completed
        assert bridge._session.bootstrap(window.get_current_url())["control_session_id"] == "owner"
