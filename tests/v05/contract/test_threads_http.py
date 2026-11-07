"""Thread-first navigation through isolated real HTTP and CLI processes."""
import json
from uuid import uuid4

import httpx

from test_capture_http import line, start
from test_query_http import eventually
from test_runtime_process import run_cli


def test_proxy_records_launch_receipt_id_through_actual_http(tmp_path, fake_upstream):
    import asyncio
    from dataclasses import replace
    from aiohttp import web
    from ccwa.proxy.forward import Forwarder
    from ccwa.proxy.routes import Routes, parse_line
    from ccwa.store import CaptureStore

    async def scenario():
        raw = CaptureStore(tmp_path).start()
        launch = str(uuid4())
        routes = Routes()
        selected = routes.register(replace(parse_line({"upstream_url": fake_upstream.url,
            "origin_kind": "launch", "launch_id": launch}), capture_enabled=True))
        captured, begin = [], raw.begin
        def observe(metadata):
            handle = begin(metadata)
            captured.append(handle)
            return handle
        raw.begin = observe
        forwarder = Forwarder(routes, raw, lambda: [], lambda: None)
        app = web.Application()
        app.router.add_route("*", "/r/{line_id}/{provider_hint}/{tail:.*}", forwarder.forward)
        runner = web.AppRunner(app)
        try:
            await forwarder.start()
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = runner.addresses[0][1]
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.post(f"http://127.0.0.1:{port}{selected.prefix}/v1/messages",
                    json={"model": "synthetic", "messages": [{"role": "user", "content": "launch probe"}]})
                assert response.status_code == 200
            assert raw.flush() and len(captured) == 1
            assert raw.get_exchange(captured[0].step_id)["launch_id"] == launch
        finally:
            await runner.cleanup()
            await forwarder.close()
            raw.close()
    asyncio.run(scenario())


def test_threads_http_cli_labels_tree_and_scoped_raw(server, fake_upstream, isolated_env):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    with httpx.Client(trust_env=False) as client:
        for name, parent in (("root", None), ("child", "root"), ("unrelated", None)):
            headers = {"user-agent": "opencode/2.0.15", "x-opencode-session": name}
            if parent:
                headers["x-parent-session-id"] = parent
            response = client.post(selected["proxy_url"]+"/v1/messages", headers=headers,
                json={"model": "synthetic", "max_tokens": 30,
                      "messages": [{"role": "user", "content": "inspect "+name}]})
            assert response.status_code == 200
    page = eventually(server, "/api/steps?limit=10", lambda p: len(p["data"]["items"]) == 3 and
        all(row["thread_id"] for row in p["data"]["items"]))
    by_session = {row["client_session_id"]: row for row in page["data"]["items"]}
    tid = by_session["root"]["thread_id"]
    resolved = server.request("GET", "/api/threads/resolve?client=opencode&client_session_id=root")
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["data"]["status"] == "unique"
    assert resolved.json()["data"]["resolution_complete"]
    assert resolved.json()["data"]["candidates"][0]["thread_id"] == tid
    tree = server.request("GET", f"/api/threads/{tid}/tree")
    assert tree.status_code == 200, tree.text
    nodes = [row["thread"] for row in tree.json()["data"]["items"] if row["kind"] == "thread"]
    assert {node["thread_id"] for node in nodes} == {tid, by_session["child"]["thread_id"]}
    own = server.request("GET", f"/api/threads/{tid}").json()
    stats = server.request("GET", own["data"]["thread"]["links"]["stats"])
    assert stats.status_code == 200, stats.text
    assert stats.json()["data"]["totals"]["step_count"] == 1
    foreign = by_session["unrelated"]["step_id"]
    rejected = server.request("GET", f"/api/steps/{foreign}/raw?direction=request&snapshot_id={own['snapshot_id']}")
    assert rejected.status_code == 404, rejected.text
    raw = server.request("GET", f"/api/steps/{by_session['root']['step_id']}/raw?direction=request&thread_id={tid}")
    assert raw.status_code == 206 and b"inspect root" in raw.content
    body = {"expected_revision": 0, "title": "clean experiment", "tags": ["review"], "note": "inspect child context"}
    key = str(uuid4())
    first = server.request("POST", f"/api/threads/{tid}/annotation", json=body, headers={"Idempotency-Key": key})
    assert first.status_code == 200, first.text
    retry = server.request("POST", f"/api/threads/{tid}/annotation", json=body, headers={"Idempotency-Key": key})
    assert retry.json()["data"] == first.json()["data"]
    command = run_cli(isolated_env, "query", "threads.get", "--id", tid)
    assert command.returncode == 0, command.stderr
    assert json.loads(command.stdout)["data"]["annotation"]["title"] == body["title"]
    changed = body | {"expected_revision": first.json()["data"]["revision"], "title": "reviewed experiment"}
    command = run_cli(isolated_env, "invoke", "threads.annotate", "--id", tid,
        "--idempotency-key", str(uuid4()), "--json", json.dumps(changed))
    assert command.returncode == 0, command.stderr
    assert json.loads(command.stdout)["data"]["title"] == changed["title"]
    tagged = server.request("GET", "/api/threads?tag=review").json()["data"]["items"]
    assert len(tagged) == 1 and tagged[0]["thread_id"] == tid
