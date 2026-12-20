// feature_ids: APP-02, APP-04, NFR-07, NFR-08
import {freezeJson} from '../core/json.mjs';
import {ContractError, isUuid} from './schema.mjs';
import {ui} from '../i18n/workspace.mjs';

export class TransportError extends Error {
  constructor(code) { super(code); this.name = 'TransportError'; this.code = code; }
}
export function errorSnapshot(error){
  return {code:error.code||error.name||'client_error',reason:error.envelope?.error?.details?.reason||error.details?.reason||error.reason||null};
}
export class ApiError extends Error {
  constructor(value, status) {
    const envelope = freezeJson(value);
    const error = envelope?.error;
    if (!error || typeof error.code !== 'string' || typeof error.message !== 'string' || typeof error.retryable !== 'boolean' || typeof envelope.request_id !== 'string' || !error.details || Array.isArray(error.details) || typeof error.details !== 'object') throw new ContractError('Invalid error envelope');
    super(error.message || error.code);
    this.name = 'ApiError';
    this.code = error.code;
    this.status = status;
    this.envelope = envelope;
  }
}
// These are UI intents, never direct execution of a URL or command from a reply.
const implementedActions = new Set(['none', 'restart_query', 'refresh_state', 'retry_later', 'open_settings', 'open_client_setup', 'open_storage', 'inspect_job', 'split_input', 'adjust_range', 'review_outcome']);
function safeParameter(key, value) {
  if (key === 'retry_after_ms' || key === 'maximum') return Number.isSafeInteger(value) && value >= 0;
  if (key === 'available_ranges') return Array.isArray(value) && value.every(range => Array.isArray(range) && range.length === 2 && range.every(n => Number.isSafeInteger(n) && n >= 0) && range[0] <= range[1]);
  if (key === 'object_ref') return value && Object.keys(value).length === 2 && typeof value.id === 'string' && /^[A-Za-z0-9_.-]{1,256}$/.test(value.id) && ['step', 'snapshot', 'source', 'release', 'upload', 'job'].includes(value.type);
  return typeof value === 'string' && /^[A-Za-z0-9_.-]{1,256}$/.test(value);
}
export function errorPresentation(error, {language, errorCatalog, actionCatalog, fallback}) {
  if (!(error instanceof ApiError)) return {title: fallback, reason: null, code: error.code || 'client_error', requestId: null, recovery: null};
  const {error: body, request_id: requestId} = error.envelope;
  const translations = errorCatalog.find(item => item.code === body.code)?.messages || {};
  const local = translations[language];
  let title = local || body.message || fallback;
  const action = body.action;
  const definition = actionCatalog.find(item => item.kind === action?.kind);
  let recovery = null;
  if (definition && action.kind !== 'none' && implementedActions.has(action.kind) && action.params && typeof action.params === 'object' && !Array.isArray(action.params)) {
    const parameters = Object.entries(action.params);
    if (parameters.every(([key, value]) => definition.params.includes(key) && safeParameter(key, value))) recovery = freezeJson({kind: action.kind, params: action.params, label: definition.labels?.[language] || action.kind});
  }
  if (recovery?.kind === 'inspect_job' && Object.hasOwn(recovery.params, 'job_id')) {
    const id = recovery.params.job_id;
    if (!isUuid(id) || (Object.hasOwn(body.details, 'job_id') && body.details.job_id !== id)) recovery = null;
    else if (body.code === 'busy' && body.details.reason === 'cache_rebuilding') title = ui('rebuild_running', language);
  }
  return {title, reason: local && body.message && !Object.values(translations).includes(body.message) ? body.message : null, code: body.code, requestId, details: body.details, recovery};
}
