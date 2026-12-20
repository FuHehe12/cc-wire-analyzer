// APP-04 / NFR-07: real loopback HTTP plus deterministic failure/abort races.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {once} from 'node:events';
import {createApiClient, createWriteIntent} from '../../../src/static/v05/services/http.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {ApiError, errorPresentation} from '../../../src/static/v05/services/errors.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {runtimeIntent, deletionIntent} from '../../../src/static/v05/services/mutations.mjs';
import {contracts, operation, guide, response, envelope, errorEnvelope, uuid, token, deferred, object} from './support.mjs';

test('real HTTP read/write uses registered route, scalar query and memory-only capability headers', async t => {
  const seen = [];
  const server = createServer(async (request, reply) => {
    let body = ''; for await (const chunk of request) body += chunk;
    seen.push({url: request.url, headers: request.headers, body, method: request.method});
    reply.setHeader('Content-Type', 'application/json'); reply.end(JSON.stringify(envelope()));
  });
  server.listen(0, '127.0.0.1'); await once(server, 'listening');
  t.after(() => { server.closeAllConnections(); server.close(); });
  const registry = contracts();
  const client = createApiClient({origin: `http://127.0.0.1:${server.address().port}`, contracts: registry});
  t.after(() => client.dispose());
  client.setUiToken(token);
  assert.equal((await client.read('sample.read', {params: {tag: ['甲', '乙']}})).data.value, 7);
  const intent = runtimeIntent(registry, 'recording.stop', {runtime_revision: 9}, {}, {uuid});
  await client.write(intent);
  assert.equal(seen[0].headers['x-ccwa-ui-token'], token, 'authorized reads retain the UI principal');
  assert.deepEqual(new URL(seen[0].url, 'http://localhost').searchParams.getAll('tag'), ['甲', '乙']);
  assert.equal(seen[1].headers['x-ccwa-ui-token'], token);
  assert.equal(seen[1].headers['idempotency-key'], uuid());
  assert.equal(JSON.parse(seen[1].body).expected_runtime_revision, 9);
  assert.equal(seen.some(call => call.url.includes(token) || call.body.includes(token)), false);
});

test('shared job polling retains UI authority while an anonymous shared read stays available', async t => {
  const seen = [];
  const server = createServer((request, reply) => {
    seen.push({url: request.url, token: request.headers['x-ccwa-ui-token']});
    reply.setHeader('Content-Type', 'application/json');
    if (new URL(request.url, 'http://localhost').pathname === '/api/jobs/ui-owned' && request.headers['x-ccwa-ui-token'] !== token) {
      reply.statusCode = 403; reply.end(JSON.stringify(errorEnvelope('capability_required')));
    } else reply.end(JSON.stringify(envelope()));
  });
  server.listen(0, '127.0.0.1'); await once(server, 'listening');
  t.after(() => { server.closeAllConnections(); server.close(); });
  const registry = createContracts(guide([operation('jobs.get', 'GET', '/api/jobs/{id}')]));
  const client = createApiClient({origin: `http://127.0.0.1:${server.address().port}`, contracts: registry});
  t.after(() => client.dispose());
  assert.equal((await client.read('jobs.get', {path: {id: 'shared'}})).data.value, 7);
  await assert.rejects(client.read('jobs.get', {path: {id: 'ui-owned'}}), {code: 'capability_required'});
  client.setUiToken(token);
  assert.equal((await client.read('jobs.get', {path: {id: 'ui-owned'}})).data.value, 7);
  client.setUiToken(null);
  await client.read('jobs.get', {path: {id: 'shared'}});
  assert.deepEqual(seen.map(call => Boolean(call.token)), [false, false, true, false]);
  assert.equal(seen.some(call => call.url.includes(token)), false);
});
test('POST without UI session is refused before transport, including shared recording stop', async () => {
  let calls = 0; const registry = contracts();
  const client = createApiClient({origin: 'http://127.0.0.1:12345', contracts: registry, fetchImpl: () => { calls++; }});
  const intent = createWriteIntent(registry, 'recording.stop', {body: {expected_runtime_revision: 3}}, {uuid});
  await assert.rejects(client.write(intent), {code: 'capability_required'});
  assert.equal(calls, 0);
  client.dispose();
});
test('duplicate write clicks share one in-flight request; explicit retry retains its key after network uncertainty', async () => {
  const registry = contracts(); const pending = deferred(); const headers = [];
  const client = createApiClient({origin: 'http://localhost:12345', contracts: registry, fetchImpl: async (url, options) => { headers.push(options.headers); return headers.length === 1 ? pending.promise : response(); }});
  client.setUiToken(token);
  const input = {expected_runtime_revision: 3};
  const intent = createWriteIntent(registry, 'recording.stop', {body: input}, {uuid}); input.expected_runtime_revision = 4;
  const a = client.write(intent), b = client.write(intent);
  assert.equal(a, b); assert.equal(headers.length, 1);
  pending.reject(new TypeError('network disconnected'));
  await assert.rejects(a, {code: 'outcome_unknown'});
  assert.equal(headers.length, 1, 'writes do not automatically retry');
  await client.write(intent);
  assert.equal(headers[0]['Idempotency-Key'], headers[1]['Idempotency-Key']);
  assert.equal(intent.body.expected_runtime_revision, 3);
  client.dispose();
});
test('CAS conflict preserves the approved revision and does not retry', async () => {
  let calls = 0; const registry = contracts();
  const client = createApiClient({origin: 'http://localhost:12345', contracts: registry, fetchImpl: async () => { calls++; return response(errorEnvelope(), 409); }});
  client.setUiToken(token);
  const intent = runtimeIntent(registry, 'recording.stop', {runtime_revision: 8}, {}, {uuid});
  await assert.rejects(client.write(intent), error => error instanceof ApiError && error.code === 'revision_conflict');
  assert.equal(calls, 1); assert.equal(intent.body.expected_runtime_revision, 8);
  client.dispose();
});
test('a response arriving after abort cannot be accepted', async () => {
  const pending = deferred(), abort = new AbortController();
  const client = createApiClient({origin: 'http://localhost:12345', contracts: contracts(), fetchImpl: () => pending.promise});
  const read = client.read('sample.read', {signal: abort.signal});
  abort.abort(); pending.resolve(response());
  await assert.rejects(read, {name: 'AbortError'});
  client.dispose();
});
test('response budget, MIME and domain contract failures do not become empty successful data', async () => {
  for (const reply of [() => new Response('x', {headers: {'Content-Type': 'text/html'}}), () => response(envelope({value: 'invalid'})), () => response(envelope({value: 1, oversize: 'x'.repeat(70000)}))]) {
    const client = createApiClient({origin: 'http://localhost:12345', contracts: contracts(), fetchImpl: async () => reply()});
    await assert.rejects(client.read('sample.read'), {code: 'contract_invalid'}); client.dispose();
  }
});
test('disposal aborts requests and revokes subsequent writes', async () => {
  const client = createApiClient({origin: 'http://localhost:12345', contracts: contracts(), fetchImpl: async (url, options) => new Promise((resolve, reject) => options.signal.addEventListener('abort', () => reject(options.signal.reason), {once: true}))});
  const read = client.read('sample.read'); client.dispose();
  await assert.rejects(read, {name: 'AbortError'});
  await assert.rejects(client.read('sample.read'), {code: 'client_disposed'});
});
test('known local error title wins while the server reason and request id remain available', () => {
  const catalog = guide(); const error = new ApiError(errorEnvelope(), 409);
  const view = errorPresentation(error, {language: 'en', errorCatalog: catalog.errors, actionCatalog: catalog.actions, fallback: 'Failed'});
  assert.equal(view.title, 'State changed.');
  assert.equal(view.reason, 'Specific server explanation');
  assert.equal(view.requestId, 'test-request');
  assert.equal(view.recovery.kind, 'refresh_state');
  const unsafe = new ApiError(errorEnvelope('revision_conflict', {kind: 'refresh_state', params: {url: 'https://attacker.test'}}), 409);
  assert.equal(errorPresentation(unsafe, {language: 'zh', errorCatalog: catalog.errors, actionCatalog: catalog.actions, fallback: '失败'}).recovery, null);
});

test('a rebuild points to its job without relabelling unrelated busy responses',()=>{
  const job=uuid(),messages={zh:'忙',en:'Busy',ja:'使用中'};
  const actionCatalog=[{kind:'inspect_job',params:['job_id'],labels:{zh:'查看任务',en:'Inspect job',ja:'処理を確認'}}];
  function present(language,reason,job_id=job){
    const value=errorEnvelope('busy',{kind:'inspect_job',params:{job_id}});
    value.error.details={reason,job_id:job};
    return errorPresentation(new ApiError(value,409),{language,actionCatalog,errorCatalog:[{code:'busy',messages}]});
  }
  for(const language of ['zh','en','ja']){
    const view=present(language,'cache_rebuilding');
    assert.equal(view.title,ui('rebuild_running',language));
    assert.equal(view.code,'busy');
    assert.equal(view.requestId,'test-request');
    assert.equal(view.reason,'Specific server explanation');
    assert.equal(view.recovery.params.job_id,job);
    assert.equal(present(language,'storage_locked').title,messages[language]);
    for(const bad of ['../wrong','..','invalid',job.replace('1','2')]){
      const invalid=present(language,'cache_rebuilding',bad);
      assert.equal(invalid.recovery,null);
      assert.equal(invalid.title,messages[language]);
    }
  }
});

test('a default server translation is not repeated as a foreign-language reason', () => {
  const catalog=guide(),value=errorEnvelope();
  value.error.message=catalog.errors.find(item=>item.code===value.error.code).messages.zh;
  const error=new ApiError(value,409);
  for(const language of ['en','ja','zh']){
    const view=errorPresentation(error,{language,errorCatalog:catalog.errors,actionCatalog:catalog.actions,fallback:'Failed'});
    assert.equal(view.reason,null);
  }
});
test('expired delete preview blocks and approved targets cannot be replaced by later scope', () => {
  const registry = createContracts(guide([operation('ui.storage.delete', 'POST', '/api/ui/storage/delete', {audience: 'ui', input_schema: object({preview_token: {type: 'string'}})})]));
  const preview = {preview_token: 'approved-source-and-dates', expires_at: '2026-09-27T00:01:00Z'};
  const intent = deletionIntent(registry, 'ui.storage.delete', preview, {now: () => Date.parse('2026-09-27T00:00:10Z'), uuid});
  preview.preview_token = 'different-targets';
  assert.equal(intent.body.preview_token, 'approved-source-and-dates');
  assert.throws(() => deletionIntent(registry, 'ui.storage.delete', preview, {now: () => Date.parse('2026-09-27T00:01:01Z'), uuid}));
});
test('raw adapter validates single ranges, version and byte length without JSON decoding', async () => {
  const registry = createContracts(guide([operation('steps.raw', 'GET', '/api/steps/{id}/raw', {output_schema: {type: 'string', contentEncoding: 'binary'}})]));
  const seen = [];
  const client = createApiClient({origin: 'http://localhost:12345', contracts: registry, fetchImpl: async (url, options) => {
    seen.push(options.headers);
    return new Response(new Uint8Array([0xe4, 0xb8, 0xad]), {status: 206, headers: {'Content-Type': 'application/octet-stream', 'Content-Range': 'bytes 0-2/3', 'ETag': 'version-a', 'X-CCWA-Capture-State': 'complete', 'X-CCWA-Fidelity': 'original'}});
  }});
  const raw = await client.readRaw('steps.raw', {path: {id: 'st_opaque'}, range: {start: 0, end: 3}});
  assert.deepEqual([...raw.bytes], [0xe4, 0xb8, 0xad]); assert.equal(seen[0].Range, 'bytes=0-2');
  assert.deepEqual(raw.range, {start: 0, end: 3, total: 3});
  await assert.rejects(client.readRaw('steps.raw', {path: {id: 'st_opaque'}, expectedETag: 'different'}), {code: 'contract_invalid'});
  await assert.rejects(client.read('steps.raw', {path: {id: 'st_opaque'}}), {code: 'contract_invalid'});
  client.dispose();
});
test('raw short reads and request timeouts remain explicit errors', async () => {
  const registry = createContracts(guide([operation('steps.raw', 'GET', '/api/steps/{id}/raw', {output_schema: {type: 'string', contentEncoding: 'binary'}})]));
  const raw = createApiClient({origin: 'http://localhost:12345', contracts: registry, fetchImpl: async () => new Response(new Uint8Array([1]), {status: 206, headers: {'Content-Type': 'application/octet-stream', 'Content-Range': 'bytes 0-2/3', 'ETag': 'v1'}})});
  await assert.rejects(raw.readRaw('steps.raw', {path: {id: 'st_opaque'}}), {code: 'contract_invalid'}); raw.dispose();
  const timed = createApiClient({origin: 'http://localhost:12345', contracts: contracts(), setTimer: callback => { callback(); return 1; }, clearTimer() {}, fetchImpl: assert.fail});
  await assert.rejects(timed.read('sample.read'), {code: 'request_timeout'}); timed.dispose();
});
