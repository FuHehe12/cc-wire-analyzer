import test from 'node:test';
import assert from 'node:assert/strict';
import { apply, applyPiAiHeaders, resolveParentSession } from '../../../tools/dsh-plugin-ccwa/index.mjs';

function makeContext(sessions = {}) {
  const listeners = new Map();
  const registeredHeaders = new Map();
  const agents = {
    get(id) {
      return sessions[id] ? { session: { header: sessions[id] } } : undefined;
    },
  };
  const deepseekLlmApiExtensions = {
    registerHeader(name, provider) {
      registeredHeaders.set(name, provider);
      return () => registeredHeaders.delete(name);
    },
  };
  const services = { agents, deepseekLlmApiExtensions };
  const ctx = {
    agents,
    deepseekLlmApiExtensions,
    get(key) { return services[key]; },
    on(event, fn) { listeners.set(event, fn); },
    inject(deps, fn) {
      if (deps.every((d) => d in services)) fn(ctx);
    },
  };
  return { ctx, listeners, registeredHeaders };
}

test('resolveParentSession returns parent only for valid subagent sessions and rejects self-parent', () => {
  const { ctx } = makeContext({
    root: { origin: 'user' },
    child: { origin: 'subagent', parentSession: 'root' },
    loop: { origin: 'subagent', parentSession: 'loop' },
    bad: { origin: 'subagent', parentSession: 'bad\r\nheader' },
  });
  assert.equal(resolveParentSession(ctx, 'root'), undefined);
  assert.equal(resolveParentSession(ctx, 'child'), 'root');
  assert.equal(resolveParentSession(ctx, 'loop'), undefined);
  assert.equal(resolveParentSession(ctx, 'bad'), undefined);
  assert.equal(resolveParentSession(ctx, undefined), undefined);
});

test('apply hooks both llm-pi-ai/request-headers waterfall and deepseekLlmApiExtensions.registerHeader', () => {
  const { ctx, listeners, registeredHeaders } = makeContext({
    root: { origin: 'user' },
    child: { origin: 'subagent', parentSession: 'root' },
  });
  apply(ctx);

  const waterfall = listeners.get('llm-pi-ai/request-headers');
  assert.equal(typeof waterfall, 'function');

  // Top-level compaction call via pi-ai
  const baseHeaders = new Headers({ 'x-existing': 'keep' });
  const topOut = waterfall({ sessionId: 'root', purpose: 'compaction' }, baseHeaders, () => baseHeaders);
  assert.equal(topOut.get('x-existing'), 'keep');
  assert.equal(topOut.get('x-deepseek-harness-session-id'), 'root');
  assert.equal(topOut.get('x-deepseek-harness-parent-session-id'), null);
  assert.equal(topOut.get('x-deepseek-harness-compact'), '1');

  // Subagent call via pi-ai
  const childHeaders = new Headers();
  const childOut = waterfall({ sessionId: 'child' }, childHeaders, () => childHeaders);
  assert.equal(childOut.get('x-deepseek-harness-session-id'), 'child');
  assert.equal(childOut.get('x-deepseek-harness-parent-session-id'), 'root');
  assert.equal(childOut.get('x-deepseek-harness-compact'), null);

  // Official DeepSeek Messages API parent-session header provider
  const parentProvider = registeredHeaders.get('x-deepseek-harness-parent-session-id');
  assert.ok(parentProvider);
  assert.equal(parentProvider.value({ sessionId: 'root' }), undefined);
  assert.equal(parentProvider.value({ sessionId: 'child' }), 'root');
});

test('applyPiAiHeaders never overwrites explicit caller headers', () => {
  const { ctx } = makeContext({ child: { origin: 'subagent', parentSession: 'root' } });
  const headers = new Headers({
    'x-deepseek-harness-session-id': 'explicit-session',
    'x-deepseek-harness-parent-session-id': 'explicit-parent',
  });
  applyPiAiHeaders(ctx, { sessionId: 'child' }, headers);
  assert.equal(headers.get('x-deepseek-harness-session-id'), 'explicit-session');
  assert.equal(headers.get('x-deepseek-harness-parent-session-id'), 'explicit-parent');
});
