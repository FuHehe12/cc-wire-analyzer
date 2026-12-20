"""Closing coordination with real threads/Event; native WebView is tested separately."""
import json
import threading
from types import SimpleNamespace

import pytest
from webview.event import Event
from webview.state import State

from ccwa.app.desktop import DesktopBridge


def setup_bridge(*, state=None, trusted=True, confirm=True):
    calls = []
    session = SimpleNamespace(trusted=lambda url: trusted,
        close=lambda: calls.append(("detach", threading.get_ident())))
    bridge = DesktopBridge(session)
    def evaluate(script):
        calls.append(("evaluate", threading.get_ident()))
        return json.dumps(state if state is not None else {"dirty": False, "lang": "zh"})
    def confirmation(title, message):
        calls.append(("confirm", threading.get_ident()))
        return confirm
    def destroy():
        calls.append(("destroy", threading.get_ident()))
        assert bridge._closing() is True
        session.close()  # Simulate the existing window.events.closed subscriber.
    bridge._window = SimpleNamespace(get_current_url=lambda: "http://local/",
        run_js=evaluate, create_confirmation_dialog=confirmation, destroy=destroy)
    return bridge, calls


def finish(bridge):
    bridge._close_thread.join(timeout=2)
    assert not bridge._close_thread.is_alive()


def test_blocking_webview_closing_event_returns_while_one_worker_checks_state():
    bridge, calls = setup_bridge()
    entered, release = threading.Event(), threading.Event()
    callback_thread = threading.get_ident()
    def evaluate(script):
        calls.append(("evaluate", threading.get_ident()))
        entered.set()
        assert release.wait(2), "GUI caller must remain free to service JS completion"
        return json.dumps({"dirty": False, "lang": "zh"})
    bridge._window.run_js = evaluate
    closing = Event(None, True)  # Installed pywebview uses this synchronous event.
    closing += bridge._closing
    try:
        assert closing.set() is True  # Cancel initial close without waiting for JS.
        assert entered.wait(2)
        first_worker = bridge._close_thread
        for _ in range(5):
            assert closing.set() is True
            assert bridge._close_thread is first_worker
        assert calls == [("evaluate", first_worker.ident)]
        assert first_worker.ident != callback_thread
    finally:
        release.set()
        finish(bridge)
    assert [kind for kind, _ in calls] == ["evaluate", "destroy", "detach"]
    assert closing.set() is False  # Approved second close does no native reads.


@pytest.mark.parametrize("confirm", [False, True])
def test_dirty_confirmation_runs_off_closing_thread_and_keeps_owner_on_cancel(confirm):
    bridge, calls = setup_bridge(state={"dirty": True, "lang": "ja"}, confirm=confirm)
    callback_thread = threading.get_ident()
    assert bridge._closing() is False
    finish(bridge)
    assert [kind for kind, _ in calls] == (["evaluate", "confirm", "destroy", "detach"]
                                         if confirm else ["evaluate", "confirm"])
    assert all(thread_id != callback_thread for _, thread_id in calls)
    assert bridge._close_approved is confirm


@pytest.mark.parametrize("failure", ["exception", "none", "invalid_json", "missing_dirty", "non_boolean"])
def test_unreadable_draft_keeps_owner_and_can_retry(failure):
    bridge, calls = setup_bridge()
    def unreadable(script):
        if failure == "exception":
            raise RuntimeError("synthetic JS failure")
        return {"none": None, "invalid_json": "{", "missing_dirty": "{}", "non_boolean": '{"dirty":"false"}'}[failure]
    bridge._window.run_js = unreadable
    assert bridge._closing() is False
    finish(bridge)
    assert not calls and bridge._close_approved is False
    bridge._window.run_js = lambda script: '{"dirty":false,"lang":"en"}'
    assert bridge._closing() is False
    finish(bridge)
    assert [kind for kind, _ in calls] == ["destroy", "detach"]


def test_untrusted_page_is_closed_without_evaluating_its_javascript():
    bridge, calls = setup_bridge(trusted=False)
    assert bridge._closing() is False
    finish(bridge)
    assert [kind for kind, _ in calls] == ["destroy", "detach"]


def test_url_read_failure_keeps_owner():
    bridge, calls = setup_bridge()
    def fail_url():
        raise RuntimeError("synthetic URL failure")
    bridge._window.get_current_url = fail_url
    assert bridge._closing() is False
    finish(bridge)
    assert not calls and bridge._close_approved is False


def test_completed_update_keeps_immediate_close_path():
    bridge, calls = setup_bridge()
    bridge._update_completed = True
    assert bridge._closing() is True
    assert bridge._close_thread is None and not calls


def test_registered_closed_event_ignores_cleanup_result_and_repeats_safely(monkeypatch, caplog):
    import webview
    from ccwa.app import desktop, desktop_update

    closes = []
    session = SimpleNamespace(origin="http://127.0.0.1:5999", detached=False)
    def close():
        closes.append(session.detached)
        session.detached = True
        return {"detached": True}  # Preserve the actual DesktopSession contract.
    session.close = close
    session.start = lambda: session
    window = SimpleNamespace(events=SimpleNamespace(
        loaded=Event(None), closing=Event(None, True), closed=Event(None)))
    window.state = State(window)
    monkeypatch.setattr(desktop_update, "recover_pending", lambda config: False)
    monkeypatch.setattr(desktop, "attach_or_start", lambda config: {})
    monkeypatch.setattr(desktop, "DesktopSession", lambda config, runtime: session)
    def create_window(*args, **kwargs):
        assert kwargs.get("js_api") is None, "generated pywebview methods require dynamic code execution"
        return window
    monkeypatch.setattr(webview, "create_window", create_window)
    def start(**kwargs):
        # Run the subscriber registered by run_desktop through the installed
        # asynchronous closed Event, including its return-value set handling.
        finished = threading.Event()
        window.events.closed += finished.set
        for _ in range(2):
            finished.clear()
            window.events.closed.set()
            assert finished.wait(2)
    monkeypatch.setattr(webview, "start", start)
    with caplog.at_level("ERROR", logger="pywebview"):
        assert desktop.run_desktop(SimpleNamespace()) == 0
    assert closes == [False, True, True]  # Two events and existing finally cleanup.
    assert not [record for record in caplog.records if record.name == "pywebview"]
