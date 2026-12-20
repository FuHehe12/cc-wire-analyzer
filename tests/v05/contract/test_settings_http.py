"""Real UI settings route protects secrets and serves the packaged B workspace."""
from test_capture_http import command


def test_workspace_and_settings_capability(server):
    page = server.request("GET", "/v05/")
    assert page.status_code == 200
    assert "/static/v05/app.mjs" in page.text
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    desktop = server.request("GET", "/v05/?desktop=1")
    assert desktop.status_code == 200
    policy = desktop.headers["Content-Security-Policy"]
    assert policy == page.headers["Content-Security-Policy"]
    assert "script-src 'self';" in policy and "'unsafe-eval'" not in policy
    assert server.request("GET", "/static/v05/app.mjs").status_code == 200
    assert server.request("GET", "/api/ui/config").status_code == 403
    token = server.exchange()["ui_token"]
    headers = {"X-CCWA-UI-Token": token}
    saved = command(server, "/api/ui/config", {"expected_revision": 0, "changes": {"scale": 125}}, token)
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["scale"] == 125
    assert command(server, "/api/ui/config", {"expected_revision": 0, "changes": {"scale": 150}}, token).status_code == 409
    assert server.request("GET", "/api/ui/config", headers=headers).json()["data"]["revision"] == 1
