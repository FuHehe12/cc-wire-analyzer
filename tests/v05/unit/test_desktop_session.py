"""Native bridge origin checks and closing never stop another controller."""
import json
from types import SimpleNamespace

import pytest

from ccwa.app.desktop import DesktopBridge
from ccwa.app.desktop_session import DesktopSession
from ccwa.core.errors import AppError


def test_bootstrap_requires_exact_native_page_and_lease(tmp_path):
    runtime = {"port": 5999, "instance_id": "synthetic-instance", "boot_id": "synthetic-boot"}
    (tmp_path/"control.json").write_text(json.dumps(runtime | {"credential": "synthetic"}), encoding="utf-8")
    calls = []
    class Client:
        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return SimpleNamespace(status_code=200, json=lambda: {"ui_token": "memory-only",
                "control_session_id": "owner", "expires_at": "future"})
    session = DesktopSession(SimpleNamespace(home=tmp_path), runtime, client=Client()).start()
    try:
        allowed = "http://127.0.0.1:5999/v05/?desktop=1#/recording/requests"
        assert session.bootstrap(allowed)["ui_token"] == "memory-only"
        assert session.bootstrap(allowed) == session.bootstrap(allowed)  # refresh reuses owner
        for url in ("https://127.0.0.1:5999/v05/", "http://127.0.0.1:5998/v05/",
                    "http://evil.test/v05/", "http://127.0.0.1:5999/api/runtime",
                    "http://u@127.0.0.1:5999/v05/", "http://127.0.0.1:5999/v05/?desktop=1&secret=x"):
            with pytest.raises(AppError):
                session.bootstrap(url)
    finally:
        session.close()
    assert calls[-1][0].endswith("/internal/ui-session/detach")
    assert calls[-1][1]["json"] == {}
    assert not any("recording/stop" in url for url, _ in calls)
    with pytest.raises(AppError):
        session.bootstrap(allowed)


def test_native_unsaved_cancel_keeps_owner():
    closed = []
    session = SimpleNamespace(trusted=lambda url: True, close=lambda: closed.append(True))
    bridge = DesktopBridge(session)
    bridge._window = SimpleNamespace(get_current_url=lambda: "http://local/", evaluate_js=lambda script: {"dirty": True, "lang": "zh"},
        create_confirmation_dialog=lambda title, text: False, destroy=session.close)
    assert bridge._closing() is False
    bridge._close_thread.join(timeout=2)
    assert not bridge._close_thread.is_alive()
    assert not closed
    bridge._window.create_confirmation_dialog = lambda title, text: True
    assert bridge._closing() is False
    bridge._close_thread.join(timeout=2)
    assert not bridge._close_thread.is_alive()
    assert bridge._closing() is True  # The next native closing event is approved.
    assert closed == [True]
