# feature_ids: APP-02, APP-03, CON-05, NFR-05, NFR-07
"""A native-owned capability lease, independent of browser timers and navigation."""
import threading
import time
from urllib.parse import urlsplit

from ccwa.app.files import read_json
from ccwa.core.errors import AppError


class DesktopSession:
    def __init__(self, config, runtime, *, heartbeat_seconds=5, client=None):
        self.config, self.runtime = config, runtime
        self.origin = f"http://127.0.0.1:{runtime['port']}"
        self.interval, self.client = heartbeat_seconds, client
        self.owned_client = client is None
        self.session = None
        self.stop = threading.Event()
        self.thread = None
        self.lock = threading.RLock()
        self.last_error = None
        self.detached = False
        self.last_heartbeat = None

    def start(self):
        if self.owned_client:
            import httpx
            self.client = httpx.Client(trust_env=False, timeout=3, follow_redirects=False)
        try:
            credentials = read_json(self.config.home/"control.json")
            if not credentials or any(credentials.get(key) != self.runtime[key] for key in ("instance_id", "boot_id")):
                raise AppError("capability_required")
            response = self.client.post(self.origin+"/internal/ui-session", json=credentials)
            if response.status_code != 200:
                raise AppError("capability_required")
            session = response.json()
            if set(session) != {"ui_token", "control_session_id", "expires_at"}:
                raise AppError("capability_required")
            self.session = session
            self.thread = threading.Thread(target=self._heartbeat, name="ccwa-desktop-lease", daemon=True)
            self.thread.start()
            return self
        except BaseException:
            if self.owned_client:
                self.client.close()
            raise

    def trusted(self, url):
        try:
            parsed = urlsplit(url)
            return (parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and
                parsed.port == self.runtime["port"] and parsed.username is None and parsed.password is None and
                parsed.path in ("/", "/v05/") and parsed.query in ("", "desktop=1"))
        except (TypeError, ValueError):
            return False

    def bootstrap(self, url):
        with self.lock:
            if not self.trusted(url) or self.stop.is_set() or self.session is None or self.last_error == "capability_required":
                raise AppError("capability_required")
            return {key: self.session[key] for key in ("ui_token", "control_session_id")}

    def _post(self, action):
        return self.client.post(self.origin+"/internal/ui-session/"+action, json={},
            headers={"X-CCWA-UI-Token": self.session["ui_token"]})

    def _heartbeat(self):
        while not self.stop.wait(self.interval):
            try:
                response = self._post("heartbeat")
                if response.status_code == 200:
                    self.last_error = None
                    self.last_heartbeat = time.monotonic()
                elif response.status_code == 403:
                    self.last_error = "capability_required"
                    return  # Expiry never silently claims a new recording owner.
                else:
                    self.last_error = "capability_unavailable"
            except Exception:
                self.last_error = "capability_unavailable"

    def close(self):
        with self.lock:
            if self.detached:
                return {"detached": True}
            self.stop.set()
            if self.thread:
                self.thread.join(timeout=4)
            try:
                if self.session is not None:
                    response = self._post("detach")
                    if response.status_code not in (200, 403):
                        raise AppError("capability_unavailable")
                self.detached = True
                return {"detached": True}
            finally:
                self.session = None
                if self.owned_client and self.client:
                    self.client.close()

    def service_stopped(self):
        """Release local handles after the updater has acquired the service lock."""
        with self.lock:
            self.stop.set()
            if self.thread:
                self.thread.join(timeout=4)
            self.session, self.detached = None, True
            if self.owned_client and self.client:
                self.client.close()
