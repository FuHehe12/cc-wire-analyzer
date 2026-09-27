"""Native session uses the real exchange, heartbeat and owner-scoped detach."""
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from ccwa.app.desktop_launcher import attach_or_start
from ccwa.app.desktop_session import DesktopSession
from test_capture_http import line, start, runtime


def test_native_attach_detach_preserves_service_and_other_owner(server, fake_upstream):
    config = SimpleNamespace(home=server.isolated.home)
    def forbidden(*args, **kwargs):
        raise AssertionError("An existing verified service must be reused")
    attached = attach_or_start(config, spawn=forbidden)
    assert attached["boot_id"] == server.ready["boot_id"]
    session = DesktopSession(config, attached, heartbeat_seconds=.15).start()
    try:
        identity = session.bootstrap(server.url+"/v05/?desktop=1")
        selected = line(server, fake_upstream.url, identity["ui_token"])
        other = line(server, fake_upstream.url, identity["ui_token"])
        assert start(server, [selected["line_id"]], identity["ui_token"]).status_code == 200
        assert start(server, [other["line_id"]]).status_code == 200
        deadline = time.monotonic()+2
        while time.monotonic() < deadline and session.last_heartbeat is None:
            time.sleep(.05)
        assert session.last_heartbeat is not None
        assert session.last_error is None
    finally:
        session.close()
    sessions = runtime(server)["recording_sessions"]
    assert len(sessions) == 1 and sessions[0]["control_session_id"] != identity["control_session_id"]
    proxy = urlsplit(selected["proxy_url"])
    assert server.request("POST", proxy.path+"/v1/messages", json={"synthetic": True}).status_code == 200
    assert server.request("GET", "/api/ui/config", headers={"X-CCWA-UI-Token": identity["ui_token"]}).status_code == 403
