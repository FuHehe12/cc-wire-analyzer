# feature_ids: APP-02, APP-03, CON-05, NFR-02, NFR-05, NFR-07
"""Small native shell: the service owns transport; this window owns one lease."""
from pathlib import Path
import sys

from ccwa.app.desktop_launcher import attach_or_start
from ccwa.app.desktop_session import DesktopSession
from ccwa.app.desktop_saves import NativeSaves


class DesktopBridge:
    def __init__(self, session):
        self._session = session
        self._window = None
        self._saves = NativeSaves(lambda: self._session.trusted(self._window.get_current_url()), self._choose_save)

    def _choose_save(self, name):
        import webview
        result = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name)
        return result[0] if result else None

    def save_begin(self, args):
        return self._saves.begin(args)

    def save_write(self, args):
        return self._saves.write(args)

    def save_commit(self, args):
        return self._saves.commit(args)

    def save_abort(self, args):
        return self._saves.abort(args)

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

    def _closing(self):
        if self._session.trusted(self._window.get_current_url()):
            try:
                state = self._window.evaluate_js("({dirty:window.__CCWA_HAS_UNSAVED_CHANGES__===true,lang:document.documentElement.lang})")
                if state and state.get("dirty"):
                    messages = {"zh": "有尚未保存的修改。关闭窗口并放弃这些修改？", "en": "Discard unsaved changes and close this window?",
                        "ja": "未保存の変更を破棄してウィンドウを閉じますか？"}
                    if not self._window.create_confirmation_dialog("CC Wire Analyzer", messages.get(state.get("lang"), messages["zh"])):
                        return False
            except Exception:
                return False  # An unreadable draft state must not discard it.
        try:
            self._saves.close()
            self._session.close()
        except Exception:
            # No new heartbeat: the service performs owner-scoped expiry.
            if sys.stderr is not None:
                print('{"event":"desktop_detach_pending"}', file=sys.stderr, flush=True)
        return True


def run_desktop(config):
    import webview
    runtime = attach_or_start(config)
    session = DesktopSession(config, runtime).start()
    bridge = DesktopBridge(session)
    window = webview.create_window("CC Wire Analyzer", session.origin+"/v05/?desktop=1", js_api=bridge,
        width=1440, height=900, min_size=(800, 600), text_select=True)
    bridge._window = window
    window.events.loaded += bridge._loaded
    window.events.closing += bridge._closing
    window.events.closed += session.close
    root = Path(__file__).resolve().parents[2]
    icon = root/"static"/"icons"/("app.ico" if sys.platform == "win32" else "app-mac.png")
    try:
        webview.start(icon=str(icon), private_mode=True)
    finally:
        bridge._saves.close()
        session.close()
    return 0
