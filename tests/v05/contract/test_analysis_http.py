"""Shared analysis runs through real recording, replay, HTTP and CLI adapters."""
import json
from urllib.parse import parse_qsl, urlsplit

import httpx

from test_capture_http import line, start
from test_query_http import eventually
from test_runtime_process import run_cli


def test_recorded_analysis_http_and_cli_share_results(server, fake_upstream, isolated_env):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    with httpx.Client(trust_env=False) as client:
        reply = client.post(selected["proxy_url"]+"/v1/messages", json={"model": "synthetic", "max_tokens": 30,
            "system": "stable system", "messages": [{"role": "user", "content": "find this synthetic target"}]})
        assert reply.status_code == 200
    page = eventually(server, "/api/steps?limit=5", lambda value: value["data"]["items"] and
        value["data"]["items"][0]["parse_state"] == "complete")
    step_id = page["data"]["items"][0]["step_id"]
    cases = (("search.list", "/api/search?q=target", ("--q", "target")),
        ("stats.get", "/api/stats?group_by=model", ("--group_by", "model")),
        ("errors.list", "/api/errors", ()), ("unknowns.list", "/api/unknowns", ()),
        ("compare.get", f"/api/compare?a={step_id}&b={step_id}&part=system", ("--a", step_id, "--b", step_id, "--part", "system")))
    for operation, path, args in cases:
        response = server.request("GET", path)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["coverage"]["complete"] is True, result
        command = run_cli(isolated_env, "query", operation, *args)
        assert command.returncode == 0, command.stderr
        public = json.loads(command.stdout)
        if operation == "stats.get":
            assert result["data"] == public["data"]
            assert result["data"]["totals"]["step_count"] == 1
        elif operation == "search.list":
            assert len(result["data"]["items"]) == 1
            assert result["data"]["items"][0]["step_id"] == step_id
            assert public["data"]["items"][0]["snippet"] == result["data"]["items"][0]["snippet"]
        elif operation == "compare.get":
            assert result["data"]["raw_equal"] and public["data"]["raw_equal"]
        else:
            assert result["data"]["items"] == public["data"]["items"] == []
    sources = server.request("GET", "/api/sources").json()
    assert sources["data"]["items"][0]["step_count"] == 1
    source_id = sources["data"]["items"][0]["source_id"]
    dates = server.request("GET", f"/api/sources/{source_id}/dates")
    assert dates.status_code == 200, dates.text
    assert dates.json()["data"]["items"][0]["step_count"] == 1
    # CLI subprocess work can exceed the desktop lease; simulate a fresh
    # native attachment rather than extending production capability lifetimes.
    token = server.exchange()["ui_token"]
    assert server.request("GET", "/api/ui/filters").status_code == 403
    facets = server.request("GET", "/api/ui/filters?fields=model", headers={"X-CCWA-UI-Token": token})
    assert facets.status_code == 200, facets.text
    assert facets.json()["data"]["facets"][0]["items"][0]["value"] == "synthetic"
    vocabulary = server.request("GET", "/api/vocabulary").json()["data"]
    assert vocabulary["terms"]
    assert server.request("GET", "/api/vocabulary?version="+vocabulary["version"]).json()["data"]["unchanged"]
    changes = server.request("GET", "/api/ui/steps/changes?snapshot_id="+page["snapshot_id"], headers={"X-CCWA-UI-Token": token})
    assert changes.status_code == 200 and changes.json()["data"]["new_count"] == 0, changes.text
    detail = server.request("GET", f"/api/steps/{step_id}?snapshot_id={page['snapshot_id']}").json()
    part = detail["data"]["parts"][0]
    path = urlsplit(part["read_link"])
    params = tuple(value for key, value in parse_qsl(path.query) for value in ("--param", key+"="+value))
    # --part is a path field here and a query field for compare.get.
    command = run_cli(isolated_env, "query", "steps.part", "--id", step_id, "--part", path.path.rsplit("/", 1)[1], *params)
    assert command.returncode == 0, command.stderr
    assert json.loads(command.stdout)["snapshot_id"] == page["snapshot_id"]
