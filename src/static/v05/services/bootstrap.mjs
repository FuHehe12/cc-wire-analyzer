// feature_ids: APP-02, APP-04, NFR-07
import {createContracts} from './contracts.mjs';
import {ContractError} from './schema.mjs';

// pywebview's generated proxies and result callbacks require dynamic code.
// Only a fresh ID crosses its shared state, which survives page navigation.
// Requests, file chunks and credentials stay in the requesting page.
function connectDesktop(bridge) {
  if (!bridge?.state || !bridge.api || typeof bridge.api.bootstrap === 'function') return;
  const pending = new Map();
  bridge.ccwa = {
    take(id) {
      const entry = pending.get(id);
      if (!entry?.request) return null;
      const request = entry.request;
      entry.request = null;
      return request;
    },
    reply(id, ok, value) {
      const entry = pending.get(id);
      if (!entry || entry.request !== null) return;
      pending.delete(id);
      if (ok) entry.resolve(value);
      else entry.reject(new Error('Native operation failed'));
    },
  };
  for (const method of ['bootstrap', 'workspace_ready', 'choose_directory', 'open_releases',
    'install_update', 'save_begin', 'save_write', 'save_commit', 'save_abort']) {
    bridge.api[method] = (...args) => new Promise((resolve, reject) => {
      const id = crypto.randomUUID();
      pending.set(id, {request: JSON.stringify([method, ...args]), resolve, reject});
      try { bridge.state.ccwaRequest = id; }
      catch (error) { pending.delete(id); reject(error); }
    });
  }
}

function validateBootstrap(value) {
  if (!value || typeof value !== 'object' || typeof value.ui_token !== 'string' ||
      !/^[\x21-\x7e]{1,4096}$/.test(value.ui_token) || typeof value.control_session_id !== 'string' ||
      !/^[\x21-\x7e]{1,256}$/.test(value.control_session_id)) throw new ContractError('Invalid desktop session');
  return {ui_token: value.ui_token, control_session_id: value.control_session_id};
}

// The marker carries no authority. Only the native bridge can exchange the
// local control credential. Ordinary browser pages do not wait for this bridge.
export async function loadUiBootstrap({host = globalThis, document = host.document, timeoutMs = 8000} = {}) {
  const injected = host.__CCWA_BOOTSTRAP__;
  delete host.__CCWA_BOOTSTRAP__;
  if (injected !== undefined) return validateBootstrap(injected);
  const marked = document?.documentElement?.dataset.desktop === 'true' ||
    new URLSearchParams(host.location?.search || '').get('desktop') === '1';
  if (!marked && typeof host.pywebview?.api?.bootstrap !== 'function') return null;
  return new Promise((resolve, reject) => {
    let started = false, settled = false;
    const finish = (error, value) => {
      if (settled) return;
      settled = true; clearTimeout(timer); host.removeEventListener('pywebviewready', ready);
      if (error) reject(error); else resolve(value);
    };
    const ready = () => {
      if (marked) connectDesktop(host.pywebview);
      if (started || typeof host.pywebview?.api?.bootstrap !== 'function') return;
      started = true;
      Promise.resolve().then(() => host.pywebview.api.bootstrap()).then(value => {
        try { finish(null, validateBootstrap(value)); } catch (error) { finish(error); }
      }, () => finish(new ContractError('Desktop session was refused')));
    };
    const timer = setTimeout(() => finish(new ContractError('Desktop bridge did not become ready')), timeoutMs);
    host.addEventListener('pywebviewready', ready);
    ready(); // Covers readiness before listener installation and page reloads.
  });
}
// The sole bootstrap URL is the registered guide.read route. Everything after
// boot uses its operation catalog; no duplicated list of product API paths.
export async function loadContracts({fetchImpl = globalThis.fetch, signal} = {}) {
  const response = await fetchImpl('/api/ai-guide?topic=contracts&format=json', {signal, credentials: 'omit', cache: 'no-store', redirect: 'error'});
  if (!response.ok || !/^application\/json(?:;|$)/i.test(response.headers.get('Content-Type') || '')) throw new ContractError('The local service guide is unavailable');
  const reader = response.body.getReader(); const decoder = new TextDecoder('utf-8', {fatal: true});
  let bytes = 0, output = '';
  try {
    while (true) { const value = await reader.read(); if (value.done) break; bytes += value.value.byteLength; if (bytes > 1048576) throw new ContractError('The operation guide is too large'); output += decoder.decode(value.value, {stream: true}); }
    output += decoder.decode();
    return createContracts(JSON.parse(output).data);
  } finally { await reader.cancel(); reader.releaseLock(); }
}
