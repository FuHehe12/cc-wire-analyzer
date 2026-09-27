"""REC-01/05, NFR-03/04: isolated HTTP transport selection experiment.

Run with the pinned environment. Only loopback synthetic bytes are used.
This verifies the candidate stack, not the unimplemented product recorder.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import gzip
import hashlib
import json
import socket

from aiohttp import web, ClientSession
import httpx
from multidict import CIMultiDict

HOP_HEADERS = {b'connection', b'keep-alive', b'proxy-authenticate',
               b'proxy-authorization', b'te', b'trailer', b'transfer-encoding', b'upgrade'}


def forwarded(headers):
    excluded = set(HOP_HEADERS)
    for key, value in headers:
        if key.lower() == b'connection':
            excluded.update(part.strip().lower() for part in value.split(b','))
    return [(k, v) for k, v in headers if k.lower() not in excluded]


@asynccontextmanager
async def server(handler):
    app = web.Application()
    app.router.add_route('*', '/{tail:.*}', handler)
    runner = web.AppRunner(app, auto_decompress=False, handler_cancellation=True)
    await runner.setup()
    sock = socket.socket()
    try:
        for port in range(5150, 6150):
            try:
                sock.bind(('127.0.0.1', port))
                break
            except OSError:
                continue
        else:
            raise RuntimeError('no free isolated probe port')
        sock.setblocking(False)
        await web.SockSite(runner, sock).start()
        yield f'http://127.0.0.1:{port}'
    finally:
        await runner.cleanup()
        sock.close()


async def probe():
    upload_first = asyncio.Event()
    cancelled = asyncio.Event()
    observations = []
    original = b'synthetic-compressed-request' * 1000
    encoded = gzip.compress(original, mtime=0)
    reply = gzip.compress(b'synthetic-compressed-response' * 800, mtime=0)
    instance_id = 'transport-probe-only'

    async def upstream(request):
        if request.path == '/stream':
            response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
            await response.prepare(request)
            await response.write(b'data: first\n\n')
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        body = bytearray()
        async for chunk in request.content.iter_any():
            body.extend(chunk)
            upload_first.set()
        observations.append((request.raw_path, request.raw_headers, bytes(body)))
        return web.Response(body=reply, headers=CIMultiDict([
            ('Content-Encoding', 'gzip'), ('Content-Type', 'application/octet-stream'),
            ('X-Repeated', 'one'), ('X-Repeated', 'two')]))

    async with server(upstream) as upstream_url:
        # Deliberately tiny proxy pool: one blocked stream must not block management.
        proxy_slots = asyncio.Semaphore(1)
        timeout = httpx.Timeout(connect=5, read=None, write=5, pool=1)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async def relay(request):
                if request.path == '/api/runtime':
                    return web.json_response({'instance_id': instance_id})
                if proxy_slots.locked():
                    return web.Response(status=503, text='busy')
                async with proxy_slots:
                    target = httpx.URL(upstream_url).copy_with(
                        raw_path=request.raw_path.encode('ascii'))
                    headers = [(k, v) for k, v in forwarded(request.raw_headers)
                               if k.lower() != b'host']
                    async with client.stream(request.method, target, headers=headers,
                                             content=request.content.iter_any()) as remote:
                        response = web.StreamResponse(status=remote.status_code,
                            headers=CIMultiDict((k.decode('latin1'), v.decode('latin1'))
                                                for k, v in forwarded(remote.headers.raw)))
                        await response.prepare(request)
                        async for chunk in remote.aiter_raw():
                            await response.write(chunk)
                        await response.write_eof()
                        return response

            async with server(relay) as relay_url:
                async with ClientSession(auto_decompress=False) as caller:
                    async with caller.get(relay_url + '/api/runtime') as ready:
                        assert (await ready.json())['instance_id'] == instance_id

                    async def chunks():
                        yield encoded[:16]
                        # If server/client buffers the whole upload, this times out.
                        await asyncio.wait_for(upload_first.wait(), timeout=5)
                        yield encoded[16:]

                    path = '/v1/a%2Fb?dup=1&dup=2&plus=a+b&case=%2f'
                    from yarl import URL
                    async with caller.post(URL(relay_url + path, encoded=True), data=chunks(),
                                           headers=CIMultiDict([
                                               ('Content-Encoding', 'gzip'),
                                               ('X-Repeated', 'a'), ('X-Repeated', 'b')])) as response:
                        assert response.status == 200
                        returned = await response.read()
                        assert returned == reply
                        assert response.headers.getall('X-Repeated') == ['one', 'two']
                    raw_path, headers, body = observations[-1]
                    assert raw_path == path, (raw_path, path)
                    assert body == encoded
                    assert [v for k, v in headers if k.lower() == b'x-repeated'] == [b'a', b'b']

                    # A long stream stays open until cancellation; no completed-body shortcut.
                    stream = await caller.get(relay_url + '/stream')
                    assert await asyncio.wait_for(stream.content.readexactly(13), 5) == b'data: first\n\n'
                    async with caller.get(relay_url + '/api/runtime') as ready:
                        assert (await ready.json())['instance_id'] == instance_id
                    async with caller.get(relay_url + '/blocked') as busy:
                        assert busy.status == 503
                    stream.close()
                    await asyncio.wait_for(cancelled.wait(), 5)
    print(json.dumps({'ok': True, 'checks': [
        'upload_reaches_upstream_before_last_client_chunk',
        'gzip_request_response_bytes', 'raw_percent_path_duplicate_query',
        'duplicate_headers_both_directions', 'first_stream_chunk_before_completion',
        'management_available_during_long_stream', 'proxy_capacity_rejection',
        'client_cancel_closes_upstream'],
        'request_sha256': hashlib.sha256(encoded).hexdigest(),
        'response_sha256': hashlib.sha256(reply).hexdigest()}))


if __name__ == '__main__':
    asyncio.run(asyncio.wait_for(probe(), 30))
