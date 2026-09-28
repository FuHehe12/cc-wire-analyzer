// feature_ids: APP-02, APP-04, NFR-07, NFR-08
import {freezeJson} from '../core/json.mjs';
import {normalizeParams, queryString, operationPath, validateEnvelope} from './contracts.mjs';
import {ApiError, TransportError} from './errors.mjs';
import {ContractError} from './schema.mjs';
import {uploadBody} from './upload.mjs';

const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export function createWriteIntent(contracts, operationId, {path = {}, params = {}, body}, {uuid = () => globalThis.crypto.randomUUID()} = {}) {
  const operation = contracts.get(operationId);
  if (operation.spec.method !== 'POST') throw new ContractError('Write intent requires a POST operation');
  if(operation.spec.request_media_type&&operation.spec.request_media_type!=='application/json')throw new ContractError('Binary uploads require a dedicated upload intent');
  operationPath(operation, path);
  const idempotencyKey = uuid();
  if (!uuidPattern.test(idempotencyKey)) throw new ContractError('Idempotency key must be a UUID');
  return freezeJson({operationId, path, params: normalizeParams(operation, params), body: operation.input(body), idempotencyKey});
}
async function readBounded(response, limit, signal) {
  if (!response.body?.getReader) throw new ContractError('Streaming response body is required');
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8', {fatal: true});
  let length = 0, text = '';
  try {
    while (true) {
      signal.throwIfAborted();
      const {done, value} = await reader.read();
      signal.throwIfAborted();
      if (done) break;
      length += value.byteLength;
      if (length > limit) throw new ContractError('Response exceeds the byte budget');
      try { text += decoder.decode(value, {stream: true}); } catch { throw new ContractError('JSON response contains invalid UTF-8'); }
    }
    try { text += decoder.decode(); } catch { throw new ContractError('JSON response ends in invalid UTF-8'); }
    try { return JSON.parse(text); } catch { throw new ContractError('Response is not JSON'); }
  } finally {
    try { await reader.cancel(); } finally { reader.releaseLock(); }
  }
}
async function readRaw(response, signal, requested, expectedETag) {
  const etag = response.headers.get('ETag');
  if (!etag || (expectedETag !== undefined && expectedETag !== etag)) throw new ContractError('Raw content version changed or is missing');
  const match = /^bytes (\d+)-(\d+)\/(\d+|\*)$/.exec(response.headers.get('Content-Range') || '');
  if (response.status !== 206 && response.status !== 200) throw new ContractError('Unexpected raw response status');
  if (response.status === 206 && !match) throw new ContractError('Raw Content-Range is missing');
  const range = match ? {start: Number(match[1]), end: Number(match[2]) + 1, total: match[3] === '*' ? null : Number(match[3])} : {start: 0, end: 0, total: null};
  if (![range.start, range.end].every(Number.isSafeInteger) || (range.total !== null && (!Number.isSafeInteger(range.total) || range.total < range.end)) || range.start > range.end || range.end - range.start > 1048576 || (requested && (range.start !== requested.start || range.end !== requested.end))) throw new ContractError('Raw range differs from the requested bounds');
  const reader = response.body?.getReader();
  if (!reader) throw new ContractError('Raw streaming body is missing');
  const chunks = []; let size = 0;
  try {
    while (true) {
      signal.throwIfAborted(); const {done, value} = await reader.read(); signal.throwIfAborted();
      if (done) break;
      size += value.byteLength;
      if (size > range.end - range.start) throw new ContractError('Raw body exceeds its declared range');
      chunks.push(value);
    }
  } finally { try { await reader.cancel(); } finally { reader.releaseLock(); } }
  if (size !== range.end - range.start) throw new ContractError('Raw body is shorter than its declared range');
  const bytes = new Uint8Array(size); let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  return Object.freeze({bytes, range: Object.freeze(range), etag, captureState: response.headers.get('X-CCWA-Capture-State'), fidelity: response.headers.get('X-CCWA-Fidelity'), nextLink: response.headers.get('Link')});
}
export function createApiClient({origin, contracts, fetchImpl = globalThis.fetch, setTimer = setTimeout, clearTimer = clearTimeout}) {
  const base = new URL(origin);
  if (!['http:', 'https:'].includes(base.protocol) || !['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname) || base.username || base.password || base.search || base.hash || base.pathname !== '/') throw new ContractError('Expected a loopback service origin');
  let uiToken = null;
  let disposed = false;
  const active = new Set();
  const writes = new WeakMap();
  async function request(operationId, {path = {}, params = {}, body, signal, idempotencyKey, binary = false, range, expectedETag, upload = null} = {}) {
    if (disposed) throw new TransportError('client_disposed');
    const operation = contracts.get(operationId);
    if (binary !== (operation.spec.output_schema.contentEncoding === 'binary')) throw new ContractError('Use the matching JSON or raw adapter');
    const values = normalizeParams(operation, params);
    const route = operationPath(operation, path);
    const query = queryString(values);
    const url = new URL(route + (query ? `?${query}` : ''), base);
    const headers = {'Accept': binary ? 'application/octet-stream' : 'application/json'};
    if (range !== undefined) {
      if (!binary || !Number.isSafeInteger(range.start) || !Number.isSafeInteger(range.end) || range.start < 0 || range.end <= range.start || range.end - range.start > 1048576) throw new ContractError('Invalid single raw byte range');
      headers.Range = `bytes=${range.start}-${range.end - 1}`;
    }
    const write = operation.spec.method === 'POST';
    // Keep the UI principal on shared reads too: jobs.get can return a UI-owned
    // preparation job. Anonymous browsers may still use shared read operations.
    if ((write || operation.spec.audience === 'ui') && !uiToken) throw new TransportError('capability_required');
    if (uiToken) headers['X-CCWA-UI-Token'] = uiToken;
    if (write) {
      if (!uuidPattern.test(idempotencyKey || '')) throw new ContractError('Missing write intent');
      headers['Idempotency-Key'] = idempotencyKey;
      headers['Content-Type'] = 'application/json';
      body = operation.input(body);
      if(upload){
        if(operation.spec.request_media_type!=='application/octet-stream')throw new ContractError('Unexpected binary upload');
        headers['Content-Type']=operation.spec.request_media_type;
        for(const [field,value] of Object.entries(body)){const header=operation.spec.input_headers?.[field];if(!header)throw new ContractError('Upload field lacks a registered header');headers[header]=operation.spec.input_schema.properties[field]['x-header-encoding']==='percent-encoded-utf8'?encodeURIComponent(value):String(value);}
      }else if(operation.spec.request_media_type&&operation.spec.request_media_type!=='application/json')throw new ContractError('Binary operation cannot use JSON write');
    } else if (body !== undefined) throw new ContractError('GET cannot have a body');
    const controller = new AbortController();
    let timedOut = false, dispatched = false;
    const abort = () => controller.abort(signal.reason);
    if (signal?.aborted) abort();
    else signal?.addEventListener('abort', abort, {once: true});
    active.add(controller);
    const timer = setTimer(() => { timedOut = true; controller.abort(new DOMException('Request timed out', 'TimeoutError')); }, operation.spec.timeout_ms);
    try {
      controller.signal.throwIfAborted();
      dispatched = true;
      const response = await fetchImpl(url.href, {method: operation.spec.method, headers, body: write ? upload||JSON.stringify(body) : undefined, signal: controller.signal, credentials: 'omit', cache: 'no-store', redirect: 'error', mode: 'same-origin'});
      controller.signal.throwIfAborted();
      if (binary && response.ok) {
        if (!/^application\/octet-stream(?:\s*;|$)/i.test(response.headers.get('Content-Type') || '')) throw new ContractError('Expected raw bytes');
        return await readRaw(response, controller.signal, range, expectedETag);
      }
      if (!/^application\/json(?:\s*;|$)/i.test(response.headers.get('Content-Type') || '')) throw new ContractError('Expected a JSON content type');
      const value = await readBounded(response, response.ok ? values.max_bytes ?? operation.spec.byte_budget : 65536, controller.signal);
      if (!response.ok) throw new ApiError(value, response.status);
      return validateEnvelope(operation, value);
    } catch (error) {
      if (write && dispatched && (timedOut || controller.signal.aborted)) throw new TransportError('outcome_unknown');
      if (timedOut) throw new TransportError('request_timeout');
      if (controller.signal.aborted) throw new DOMException('Read cancelled', 'AbortError');
      if (error instanceof ApiError || error instanceof ContractError) throw error;
      throw new TransportError(write ? 'outcome_unknown' : 'connection_unavailable');
    } finally {
      clearTimer(timer);
      signal?.removeEventListener('abort', abort);
      active.delete(controller);
    }
  }
  return Object.freeze({
    read(operationId, options) {
      if (contracts.get(operationId).spec.method !== 'GET') return Promise.reject(new ContractError('Use a write intent for POST'));
      return request(operationId, options);
    },
    readRaw(operationId, options) {
      if (contracts.get(operationId).spec.method !== 'GET') return Promise.reject(new ContractError('Raw adapter is read-only'));
      return request(operationId, {...options, binary: true});
    },
    write(intent, {signal} = {}) {
      if (!Object.isFrozen(intent) || contracts.get(intent.operationId).spec.method !== 'POST') return Promise.reject(new ContractError('Expected a frozen write intent'));
      if (writes.has(intent)) return writes.get(intent);
      const pending = request(intent.operationId, {...intent, signal}).finally(() => writes.delete(intent));
      writes.set(intent, pending);
      return pending;
    },
    upload(intent,{signal}={}) {
      const bytes=uploadBody(intent);if(writes.has(intent))return writes.get(intent);
      const pending=request(intent.operationId,{...intent,signal,upload:bytes}).finally(()=>writes.delete(intent));writes.set(intent,pending);return pending;
    },
    setUiToken(token) {
      if (token !== null && (typeof token !== 'string' || !/^[A-Za-z0-9_-]{20,256}$/.test(token))) throw new ContractError('Invalid capability token');
      uiToken = token;
    },
    dispose() { disposed = true; uiToken = null; for (const controller of active) controller.abort(); active.clear(); },
  });
}
