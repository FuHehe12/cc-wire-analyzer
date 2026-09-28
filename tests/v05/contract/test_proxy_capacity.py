"""A1-04: saturating the actual relay must not starve management HTTP."""
import asyncio

from aiohttp import ClientSession, ClientTimeout, TCPConnector

from test_capture_http import line, start


def test_64_live_streams_leave_management_available_and_release_capacity(server, fake_upstream):
    selected = line(server, fake_upstream.url, server.exchange()["ui_token"])
    assert start(server, [selected["line_id"]]).status_code == 200
    target = selected["proxy_url"]+"/v1/messages"

    async def run():
        opened = []
        async with ClientSession(trust_env=False, connector=TCPConnector(limit=80),
                                 timeout=ClientTimeout(total=20)) as client:
            try:
                # Admit in small waves: backlog size is an OS property, not the
                # product's live connection limit. All streams remain active.
                for _ in range(16):
                    batch = await asyncio.gather(*(client.post(target,
                        json={"stream": True, "messages": []},
                        headers={"X-Fixture-Mode": "infinite"}) for _ in range(4)))
                    opened.extend(batch)
                    assert all(response.status == 200 for response in batch)
                async with client.get(server.url+"/api/runtime") as state:
                    assert state.status == 200
                    assert (await state.json())["data"]["active_connections"] == 64
                async with client.post(target, json={"messages": []}) as rejected:
                    assert rejected.status == 409
                    assert (await rejected.json())["error"]["code"] == "busy"
                async with client.get(server.url+"/api/ai-guide") as guide:
                    assert guide.status == 200
                    assert await guide.read()
            finally:
                for response in opened:
                    response.close()
            for _ in range(100):
                async with client.get(server.url+"/api/runtime") as state:
                    if (await state.json())["data"]["active_connections"] == 0:
                        break
                await asyncio.sleep(.05)
            else:
                raise AssertionError("Cancelled streams retained proxy capacity")
            async with client.post(target, json={"messages": []}) as next_request:
                assert next_request.status == 200
                assert await next_request.read()
    asyncio.run(run())
