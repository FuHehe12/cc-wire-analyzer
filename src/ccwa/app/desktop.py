# feature_ids: APP-02, APP-03, CON-05, NFR-02, NFR-05, NFR-07
"""Small native shell: the service owns transport; this window owns one lease."""
import json
from pathlib import Path
import re
import sys
import threading

from ccwa.app.desktop_launcher import attach_or_start
from ccwa.app.desktop_session import DesktopSession
from ccwa.app.desktop_saves import NativeSaves
from ccwa.core.errors import AppError


def _dialog_path(selection):
    # A single selection can be a path string (Cocoa save) or a sequence.
    if selection is None or selection in ("", (), []):
        return None
    if isinstance(selection, (list, tuple)) and len(selection) == 1:
        selection = selection[0]
    if not isinstance(selection, str) or not Path(selection).is_absolute():
        raise AppError("bad_parameter", details={"field": "path"})
    return selection


class DesktopBridge:
    def __init__(self, session):
        self._session = session
        self._window = None
        self._update_completed = False
        self._close_approved = False
        self._close_check = threading.Lock()
        self._close_thread = None
        self._saves = NativeSaves(lambda: self._session.trusted(self._window.get_current_url()), self._choose_save)

    def _request(self, event, key, identity):
        # State notifications run off the GUI thread. Never put payloads or
        # replies in shared state: pywebview replays it into subsequent pages.
        if (event != "change" or key != "ccwaRequest" or not isinstance(identity, str)
                or not re.fullmatch(r"[0-9a-f-]{36}", identity)):
            return
        # Never tear down the view while another native call awaits WebKit.
        with self._close_check:
            if not self._close_approved and not self._update_completed:
                self._dispatch(identity)

    def _dispatch(self, identity):
        url = self._window.get_current_url()
        if not self._session.trusted(url):
            return
        # Also check at execution time, in case navigation raced the native read.
        page = json.dumps(url.split("#", 1)[0])
        channel = f'location.href.split("#")[0] === {page} && window.pywebview?.ccwa'
        raw = self._window.run_js(f'{channel}?.take("{identity}")')
        if not isinstance(raw, str):
            return
        actions = {method.__name__: method for method in (
            self.bootstrap, self.workspace_ready, self.choose_directory, self.open_releases,
            self.install_update, self.save_begin, self.save_write, self.save_commit, self.save_abort)}
        handoff = False
        try:
            request = json.loads(raw)
            if not isinstance(request, list):
                raise ValueError("Expected a native call")
            name, *args = request
            result = actions[name](*args)
            handoff = name == "install_update" and result["ok"]
            reply = json.dumps([identity, True, result])
        except Exception:
            # File paths, native exceptions and session credentials are private.
            reply = json.dumps([identity, False, None])
        try:
            if self._session.trusted(self._window.get_current_url()):
                self._window.run_js(f"{channel}?.reply(...{reply})")
        finally:
            # Closing before the synchronous JS completion leaves WebKit
            # waiting forever on a callback from an already destroyed view.
            if handoff:
                self._update_completed = True
                # The updater owns shutdown now. A late detach could reach
                # the replacement service or stall the old window's exit.
                try:
                    self._session.service_stopped()
                finally:
                    self._window.destroy()

    def _draft_state(self):
        raw = self._window.run_js(
            "JSON.stringify({dirty:window.__CCWA_HAS_UNSAVED_CHANGES__,lang:document.documentElement.lang})")
        if not isinstance(raw, str):
            return None
        state = json.loads(raw)
        return state if isinstance(state, dict) and type(state.get("dirty")) is bool else None

    def _choose_save(self, name):
        import webview
        result = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name)
        return _dialog_path(result)

    def save_begin(self, args):
        return self._saves.begin(args)

    def save_write(self, args):
        return self._saves.write(args)

    def save_commit(self, args):
        return self._saves.commit(args)

    def save_abort(self, args):
        return self._saves.abort(args)

    def choose_directory(self):
        self._session.bootstrap(self._window.get_current_url())
        import webview
        selected = _dialog_path(self._window.create_file_dialog(webview.FileDialog.FOLDER))
        if not selected:
            return None
        self._session.bootstrap(self._window.get_current_url())
        from ccwa.app.directories import Directories
        from ccwa.app.files import current_user_sid
        config = self._session.config
        return Directories(config.home, current_user_sid(), test_root=config.test_root).enroll(selected)

    def install_update(self, args):
        try:
            self._session.bootstrap(self._window.get_current_url())
            state = self._draft_state()
            if state is None or state["dirty"]:
                raise AppError("busy", details={"reason": "unsaved_changes"})
            from ccwa.app.desktop_update import apply
            result = apply(self._session, args)
            return {"ok": True, **result}
        except AppError as error:
            return {"ok": False, "code": error.code, "details": dict(error.details)}
        except Exception:
            return {"ok": False, "code": "capability_unavailable", "details": {"reason": "native_update_failed"}}

    def open_releases(self):
        self._session.bootstrap(self._window.get_current_url())
        from ccwa.app.update_source import RELEASES_PAGE
        import webbrowser
        return {"opened": bool(webbrowser.open(RELEASES_PAGE))}

    def bootstrap(self):
        # The webview bridge exists on navigated pages too: every capability
        # release must inspect the actual current native URL.
        return self._session.bootstrap(self._window.get_current_url())

    def _loaded(self):
        if not self._session.trusted(self._window.get_current_url()):
            try:
                self._saves.close()
                self._session.close()
            finally:
                self._window.destroy()

    def workspace_ready(self):
        self._session.bootstrap(self._window.get_current_url())
        from ccwa.app.desktop_update import mark_desktop_ready
        mark_desktop_ready(self._session.config)

    def _closed(self):
        # pywebview collects callback results in a set; the session's cleanup
        # result is a dict and must not escape this event adapter.
        self._session.close()

    def _closing(self):
        if self._update_completed or self._close_approved:
            return True
        # pywebview closing runs synchronously on the GUI thread. Even a clean
        # page's run_js needs that thread for its completion callback.
        if self._close_check.acquire(blocking=False):
            try:
                self._close_thread = threading.Thread(target=self._check_close,
                    name="ccwa-desktop-close", daemon=True)
                self._close_thread.start()
            except Exception:
                self._close_check.release()
        return False

    def _check_close(self):
        try:
            if self._session.trusted(self._window.get_current_url()):
                state = self._draft_state()
                if state is None:
                    return  # An unreadable draft state must not discard it.
                if state["dirty"]:
                    messages = {"zh": "有尚未保存的修改。关闭窗口并放弃这些修改？", "en": "Discard unsaved changes and close this window?",
                        "ja": "未保存の変更を破棄してウィンドウを閉じますか？"}
                    if not self._window.create_confirmation_dialog("CC Wire Analyzer", messages.get(state.get("lang"), messages["zh"])):
                        return
            self._close_approved = True
            # No network cleanup between the draft decision and closing. The
            # existing closed/finally handlers release the lease and save sinks.
            self._window.destroy()  # Its next closing callback only reads approval.
        except Exception:
            self._close_approved = False
            if sys.stderr is not None:
                print('{"event":"desktop_close_check_failed"}', file=sys.stderr, flush=True)
        finally:
            self._close_check.release()


def run_desktop(config):
    from ccwa.app.desktop_update import recover_pending
    if recover_pending(config):
        return 0
    import webview
    runtime = attach_or_start(config)
    session = DesktopSession(config, runtime).start()
    bridge = DesktopBridge(session)
    window = webview.create_window("CC Wire Analyzer", session.origin+"/v05/?desktop=1",
        width=1440, height=900, min_size=(800, 600), text_select=True)
    bridge._window = window
    window.state += bridge._request
    window.events.loaded += bridge._loaded
    window.events.closing += bridge._closing
    window.events.closed += bridge._closed
    root = Path(__file__).resolve().parents[2]
    icon = root/"static"/"icons"/("app.ico" if sys.platform == "win32" else "app-mac.png")
    try:
        webview.start(icon=str(icon), private_mode=True)
    finally:
        bridge._saves.close()
        session.close()
    return 0
