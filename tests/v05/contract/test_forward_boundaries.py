"""Production forwarding over sockets, real captured terminal facts."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from aiohttp import ClientSession, ClientPayloadError, web

from ccwa.app.clients import Clients
from ccwa.core.errors import AppError
from ccwa.proxy.forward import Forwarder
from ccwa.proxy.routes import Routes, parse_line
from ccwa.store import CaptureStore


@asynccontextmanager
async def relay(tmp_path, upstream, *, recording=True, observed=None):
    raw = CaptureStore(tmp_path).start()
    routes = Routes()
    line = routes.register(parse_line({"upstream_url": upstream}))
    if recording:
        routes.capture([line.line_id], "synthetic-owner", "synthetic-session")
    listeners = []
    forward = Forwarder(routes, raw, lambda: listeners, lambda: None, observed=observed)
    await forward.start()
    # Test instance only: production defaults stay unchanged.
    forward.client.timeout = httpx.Timeout(connect=.2, read=.2, write=.2, pool=.2)

    @web.middleware
    async def errors(request, handler):
        try:
            return await handler(request)
        except AppError as error:
            return web.json_response({"code": error.code}, status=502)

    app = web.Application(middlewares=[errors])
    app.router.add_route("*", "/r/{line_id}/{provider_hint}/{tail:.*}", forward.forward)
    runner = web.AppRunner(app, handler_cancellation=True, access_log=None, shutdown_timeout=1)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        listeners.append(("127.0.0.1", port))
        yield SimpleNamespace(raw=raw, forward=forward, routes=routes, line=line,
                              url=f"http://127.0.0.1:{port}{line.prefix}")
    finally:
        await runner.cleanup()
        await forward.close()
        raw.close()


@asynccontextmanager
async def origin(mode):
    release = asyncio.Event()
    async def handle(request):
        await request.read()
        if mode == "before_headers":
            await release.wait()
            return web.Response(body=b"late")
        if mode == "empty":
            return web.Response(body=b"")
        response = web.StreamResponse()
        await response.prepare(request)
        await response.write(b"first")
        if mode == "active":
            for _ in range(12):
                await asyncio.sleep(.05)
                await response.write(b"more")
        else:
            await release.wait()
        await response.write_eof()
        return response
    app = web.Application()
    app.router.add_post("/{tail:.*}", handle)
    runner = web.AppRunner(app, access_log=None, handler_cancellation=True, shutdown_timeout=1)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        yield f"http://127.0.0.1:{runner.addresses[0][1]}"
    finally:
        release.set()
        await runner.cleanup()


async def completed(proxy):
    for _ in range(100):
        if proxy.forward.active == 0:
            break
        await asyncio.sleep(.02)
    assert proxy.forward.active == 0
    assert proxy.routes.connections[proxy.line.line_id] == 0
    assert await asyncio.to_thread(proxy.raw.flush)
    return [proxy.raw.get_exchange(row["step_id"]) for row in proxy.raw.list_exchanges()]


@pytest.mark.parametrize("mode", ["before_headers", "after_first", "active", "empty", "cancel", "off"])
def test_actual_idle_timeout_and_capture_endings(tmp_path, mode):
    async def run():
        async with origin("empty" if mode == "off" else mode) as upstream:
            async with relay(tmp_path, upstream, recording=mode != "off") as proxy:
                async with ClientSession(trust_env=False) as client:
                    async with client.post(proxy.url+"/body", data=b"request") as response:
                        if mode == "before_headers":
                            assert response.status == 502
                            assert (await response.json())["code"] == "upstream_unavailable"
                        elif mode == "after_first":
                            assert await response.content.readexactly(5) == b"first"
                            with pytest.raises(ClientPayloadError):
                                await response.read()
                        elif mode == "cancel":
                            assert await response.content.readexactly(5) == b"first"
                            response.close()
                        else:
                            assert response.status == 200
                            assert await response.read() == (b"first"+b"more"*12 if mode == "active" else b"")
                rows = await completed(proxy)
                if mode == "off":
                    assert rows == []
                    return
                assert len(rows) == 1
                expected = "read_timeout" if mode in {"before_headers", "after_first"} else "cancelled" if mode == "cancel" else "normal"
                assert rows[0]["transport_end"] == expected
                assert rows[0]["capture_state"] == ("complete" if expected == "normal" else "partial")
                assert rows[0]["status_code"] == (None if mode == "before_headers" else 200)
    asyncio.run(run())


def test_actual_write_idle_timeout_releases_exchange(tmp_path):
    async def run():
        release = asyncio.Event()
        handlers = set()
        async def blocked(reader, writer):
            task = asyncio.current_task()
            handlers.add(task)
            try:
                await release.wait()  # TCP accepted, receive buffer never consumed.
            finally:
                writer.close()
                await writer.wait_closed()
                handlers.discard(task)
        upstream = await asyncio.start_server(blocked, "127.0.0.1", 0, limit=1024)
        try:
            async with relay(tmp_path, f"http://127.0.0.1:{upstream.sockets[0].getsockname()[1]}") as proxy:
                async def upload():
                    for _ in range(1024):
                        yield b"x"*65536
                async with ClientSession(trust_env=False) as client:
                    async with client.post(proxy.url+"/body", data=upload()) as response:
                        assert response.status == 502
                rows = await completed(proxy)
                assert len(rows) == 1
                assert rows[0]["transport_end"] == "write_timeout"
                assert rows[0]["capture_state"] == "partial"
        finally:
            release.set()
            upstream.close()
            await upstream.wait_closed()
            await asyncio.gather(*handlers)
    asyncio.run(run())


def test_injected_connect_timeout_preserves_pre_response_boundary(tmp_path):
    async def run():
        async with relay(tmp_path, "http://127.0.0.1:9") as proxy:
            await proxy.forward.client.aclose()
            async def failed(request):
                raise httpx.ConnectTimeout("synthetic connect timeout")
            proxy.forward.client = httpx.AsyncClient(transport=httpx.MockTransport(failed))
            async with ClientSession(trust_env=False) as client:
                async with client.post(proxy.url+"/body", data=b"request") as response:
                    assert response.status == 502
            rows = await completed(proxy)
            assert len(rows) == 1
            assert rows[0]["transport_end"] == "connect_error"
            assert rows[0]["status_code"] is None
            assert rows[0]["capture_state"] == "partial"
    asyncio.run(run())


def test_observation_failure_never_blocks_forwarding(tmp_path):
    """Observation is auxiliary; its failure must not fail the request."""
    def broken_observer(*args, **kwargs):
        raise RuntimeError("observer crashed")
    async def run():
        async with origin("active") as upstream:
            async with relay(tmp_path, upstream, observed=broken_observer) as proxy:
                async with ClientSession(trust_env=False) as client:
                    async with client.post(proxy.url+"/body", data=b"payload") as response:
                        assert response.status == 200
                        assert await response.read() == b"first"+b"more"*12
                rows = await completed(proxy)
                assert len(rows) == 1 and rows[0]["capture_state"] == "complete"
    asyncio.run(run())


def test_percent_encoded_non_ascii_path_forwards_verbatim(tmp_path):
    """Raw non-ASCII bytes are rejected by the HTTP parser itself, so the
    real shape is percent-encoded ASCII; it must forward and record verbatim."""
    async def run():
        async with origin("empty") as upstream:
            async with relay(tmp_path, upstream) as proxy:
                async with ClientSession(trust_env=False) as client:
                    async with client.post(proxy.url+"/bo%d1%8ady", data=b"abc") as response:
                        assert response.status == 200
                rows = await completed(proxy)
                assert len(rows) == 1
                assert rows[0]["request_target_safe"].lower().endswith("/bo%d1%8ady")
                assert rows[0]["capture_state"] == "complete"
    asyncio.run(run())


def test_clients_observe_records_diagnostic_instead_of_raising():
    """A broken planner surfaces client_observation_failed, never an exception."""
    class CrashingPlanner:
        def observe(self, *args, **kwargs):
            raise KeyError("plan internals changed")
    class HealthyPlanner:
        def observe(self, *args, **kwargs):
            return None
    class Runtime:
        def __init__(self):
            self.changed_calls = 0
        def changed(self):
            self.changed_calls += 1
    runtime = Runtime()
    manager = object.__new__(Clients)
    manager.planner, manager.runtime, manager._errors = CrashingPlanner(), runtime, {}
    Clients.observe(manager, "line-1", user_agent="agent", path="/v1/messages")
    assert manager.last_error == "client_observation_failed" and runtime.changed_calls == 1
    Clients.observe(manager, "line-1", user_agent="agent", path="/v1/messages")
    assert runtime.changed_calls == 1  # no repeated notifications for the same failure
    manager.planner = HealthyPlanner()
    Clients.observe(manager, "line-1", user_agent="agent", path="/v1/messages")
    assert manager.last_error is None and runtime.changed_calls == 2  # recovery clears the notice


def test_proxy_never_replays_a_previous_callers_cookie(isolated_env):
    async def run():
        received = []
        async def endpoint(request):
            received.append(request.headers.getall("Cookie", []))
            response = web.Response(body=b"ok")
            response.headers.add("Set-Cookie", "first=synthetic; Path=/")
            response.headers.add("Set-Cookie", "second=value; Path=/")
            return response
        app = web.Application()
        app.router.add_get("/api", endpoint)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            address = f"http://127.0.0.1:{runner.addresses[0][1]}"
            async with relay(isolated_env.home, address) as proxy:
                for headers in ({}, {}, {"Cookie": "third=explicit"}):
                    async with ClientSession() as client:
                        async with client.get(proxy.url+"/api", headers=headers) as response:
                            assert await response.read() == b"ok"
                            assert response.headers.getall("Set-Cookie") == [
                                "first=synthetic; Path=/", "second=value; Path=/"]
                assert received == [[], [], ["third=explicit"]]
                assert not proxy.forward.client.cookies
                rows = await completed(proxy)
                assert len(rows) == 3
                assert all("third=explicit" not in str(row) and "first=synthetic" not in str(row) for row in rows)
        finally:
            await runner.cleanup()
    asyncio.run(run())
