// APP-02/03 / NFR-07: deterministic scheduler, no sleeps or browser APIs.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createPoller} from '../../../src/static/v05/services/polling.mjs';
import {createPreferenceMirror} from '../../../src/static/v05/core/preferences.mjs';
import {ApiError} from '../../../src/static/v05/services/errors.mjs';
import {deferred, errorEnvelope} from './support.mjs';

function clock() {
  const timers = new Map(); let id = 0;
  return {setTimer(fn, delay) { timers.set(++id, {fn, delay}); return id; }, clearTimer(key) { timers.delete(key); },
    next() { const [key, task] = timers.entries().next().value; timers.delete(key); return task.fn(); },
    delays: () => [...timers.values()].map(task => task.delay)};
}
test('subscribers share a read; visibility changes never overlap an in-flight request', async () => {
  const timer = clock(), pending = deferred(), observed = [];
  let reads = 0;
  const poll = createPoller(timer);
  const options = {read: () => { reads++; return pending.promise; }};
  const removeA = poll.subscribe('runtime', options, {received: value => observed.push(['a', value])});
  const removeB = poll.subscribe('runtime', options, {received: value => observed.push(['b', value])});
  assert.deepEqual(timer.delays(), [0]);
  const active = timer.next(); poll.setVisible(false); poll.refresh('runtime');
  assert.equal(reads, 1); assert.deepEqual(timer.delays(), []);
  pending.resolve({revision: 1}); await active;
  assert.equal(observed.length, 2); assert.deepEqual(timer.delays(), [15000]);
  removeA(); assert.equal(timer.delays().length, 1); removeB(); assert.equal(timer.delays().length, 0);
  poll.dispose();
});
test('network polling backs off to 15 seconds; known non-retryable API errors stop', async () => {
  const timer = clock(); const poll = createPoller(timer); let errors = 0;
  poll.subscribe('runtime', {read: async () => { throw new Error('synthetic disconnection'); }}, {failed: () => errors++});
  for (const expected of [3000, 6000, 12000, 15000]) { await timer.next(); assert.deepEqual(timer.delays(), [expected]); }
  assert.equal(errors, 4); poll.dispose();
  const other = createPoller(timer);
  other.subscribe('denied-job', {read: async () => { throw new ApiError(errorEnvelope('capability_required', {kind: 'none', params: {}}), 403); }}, {failed: () => {}});
  await timer.next(); assert.deepEqual(timer.delays(), []); other.dispose();
});
test('terminal jobs and disposed windows stop polling; a late read does not notify', async () => {
  const timer = clock(), pending = deferred(); let received = 0;
  const poll = createPoller(timer);
  poll.subscribe('job', {read: async () => ({state: 'succeeded'}), interval: 1000, isTerminal: value => value.state === 'succeeded'}, {received: () => received++});
  await timer.next(); assert.deepEqual(timer.delays(), []); assert.equal(received, 1);
  poll.subscribe('runtime', {read: () => pending.promise}, {received: () => received++});
  const active = timer.next(); poll.dispose(); pending.resolve({revision: 2}); await active;
  assert.equal(received, 1); assert.deepEqual(timer.delays(), []);
});
test('display mirror writes only confirmed non-sensitive preferences and reports corrupt storage', () => {
  const items = new Map(); const storage = {getItem: key => items.get(key) ?? null, setItem: (key, value) => items.set(key, value), removeItem: key => items.delete(key)};
  const mirror = createPreferenceMirror({storage, validate: value => { assert.equal(value.version, 1); assert.ok(['light', 'dark', 'system'].includes(value.appearance)); }});
  const settings = {revision: 2, appearance: 'dark', language: 'zh', scale: 1, ui_token: 'secret', workspace: {search: 'private'}, display: {density: 'standard', text_size: 16, columns: {requests: {order: ['time'], visible: ['time'], widths: {time: 140}}}, layout: {list_fraction: .42, part_tree_width: 208}}};
  assert.equal(mirror.saveConfirmed(settings).saved, true);
  assert.equal([...items.values()][0].includes('secret'), false); assert.equal([...items.values()][0].includes('private'), false);
  assert.equal(mirror.load().value.revision, 2);
  items.set('ccwa-v05-display-v1', '{broken'); assert.equal(mirror.load().reason, 'display_mirror_invalid');
  const blocked = createPreferenceMirror({storage: {setItem() { throw new Error('quota'); }}, validate() {}});
  assert.equal(blocked.saveConfirmed(settings).saved, false);
});
