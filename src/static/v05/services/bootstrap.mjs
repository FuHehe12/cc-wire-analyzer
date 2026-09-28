// feature_ids: APP-02, APP-04, NFR-07
import {createContracts} from './contracts.mjs';
import {ContractError} from './schema.mjs';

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
