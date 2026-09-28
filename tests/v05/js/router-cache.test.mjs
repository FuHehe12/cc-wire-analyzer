// APP-02 / NFR-07/08: bounded state, exact routing and safe continuation.
import test from 'node:test';
import assert from 'node:assert/strict';
import {parseHash, serializeRoute, createNavigation,workspacePaths,workspaceRouteView} from '../../../src/static/v05/core/router.mjs';

test('each workspace tab has a reloadable route without persisting private search terms',()=>{
  for(const [view,path] of Object.entries(workspacePaths)){
    const route=parseHash('#'+path,{timezone:'UTC'});
    assert.equal(workspaceRouteView(route.path),view);
    assert.throws(()=>parseHash('#'+path+'?q=private',{timezone:'UTC'}));
  }
});
import {createCache, cacheKey} from '../../../src/static/v05/services/cache.mjs';
import {continuation} from '../../../src/static/v05/services/query.mjs';
import {contracts} from './support.mjs';

const options = {timezone: 'Asia/Shanghai'};
test('route roundtrip encodes once and refuses sensitive/duplicate/invalid parameters', () => {
  const route = parseHash('#/recording/requests?source=local&since=2026-09-27T00%3A00%3A00Z&until=2026-09-28T00%3A00%3A00Z&step=st_a&part=message.0', options);
  assert.deepEqual(parseHash(serializeRoute(route, {...options, forShare: true}), options), route);
  for (const query of ['?q=private', '?ui_token=secret', '?source=local&source=all', '?step=%ZZ', '?step=%ED%A0%80', '?part=message.0', '?since=2026-09-27T00:00:00Z']) assert.throws(() => parseHash('#/recording/requests' + query, options));
  assert.throws(() => parseHash('#/recording/requests?step=' + 'a'.repeat(4096), options));
  assert.throws(() => parseHash('#/recording/timeline', options));
  assert.throws(() => parseHash('#/unknown/path', options));
  assert.equal(parseHash('', options).kind, 'restore-workspace');
});
test('sharing an implicit today range is refused and source identity is validated', () => {
  const route = parseHash('#/recording/requests', options);
  assert.throws(() => serializeRoute(route, {...options, forShare: true}));
  assert.throws(() => parseHash('#/recording/requests?source=some-directory', options));
  assert.throws(() => parseHash('#/recording/requests?since=2026-09-28T00:00:00Z&until=2026-09-27T00:00:00Z', options));
});
test('history keeps in-memory search but only projects non-sensitive mirror fields', () => {
  const nav = createNavigation({limit: 2});
  const route = parseHash('#/settings/display', options);
  nav.push({route, search: 'private body', token: 'must-not-persist', anchor: {objectId: 'st_a', offset: 9}});
  nav.push({route, search: 'second'});
  assert.equal(nav.back().search, 'private body');
  const mirror = JSON.stringify(nav.safeMirror(options));
  assert.equal(mirror.includes('private'), false); assert.equal(mirror.includes('persist'), false);
  nav.push({route, search: 'replacement'});
  assert.equal(nav.forward().search, 'replacement');
});
test('continuation refuses other origins, writes, changed routes and unknown parameters', () => {
  const registry = contracts(); const origin = 'http://localhost:12345';
  assert.equal(continuation(registry, 'sample.read', '/api/samples?cursor=abc', origin).params.cursor, 'abc');
  for (const path of ['https://attacker.test/api/samples', '//attacker.test/api/samples', '/api/other?cursor=abc', '/api/samples?extra=secret', '/api/samples?cursor=a&cursor=b']) assert.throws(() => continuation(registry, 'sample.read', path, origin));
  assert.throws(() => continuation(registry, 'recording.stop', '/api/recording/stop', origin));
});
test('cache keys separate source, part version, representation and exact range', () => {
  const base = {operation: 'steps.part', params: {}, ref: {source_id: 'a', id: 'st_x'}, versions: {parse: 1}, representation: 'text', range: [0, 10]};
  const key = cacheKey(base);
  for (const change of [{ref: {source_id: 'b', id: 'st_x'}}, {versions: {parse: 2}}, {representation: 'raw'}, {range: [10, 20]}]) assert.notEqual(cacheKey({...base, ...change}), key);
});
test('LRU budgets are independent and pinned invalidated content cannot be served again', () => {
  const cache = createCache({structuredBytes: 60, textBytes: 60});
  assert.equal(cache.set('a', '甲'.repeat(10), {kind: 'text', tags: ['source-a']}), true);
  const release = cache.pin('a');
  assert.equal(cache.set('b', '乙'.repeat(12), {kind: 'text'}), false);
  assert.equal(cache.set('c', {n: 1}), true);
  cache.invalidate(['source-a']); assert.equal(cache.get('a'), undefined);
  release(); assert.equal(cache.set('b', '乙'.repeat(12), {kind: 'text'}), true);
  assert.ok(cache.stats().text <= 60); assert.ok(cache.stats().structured <= 60);
});
test('releasing an old pin after clear cannot delete a newly cached same key', () => {
  const cache = createCache({structuredBytes: 100}); cache.set('a', {n: 1}, {tags: ['old']});
  const release = cache.pin('a'); cache.invalidate(['old']); cache.clear(); cache.set('a', {n: 2}); release();
  assert.equal(cache.get('a').n, 2);
});
