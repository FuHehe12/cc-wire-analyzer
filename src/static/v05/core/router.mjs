// feature_ids: APP-02, PRO-05, SEQ-05, NFR-07, NFR-08
import {freezeJson} from './json.mjs';
import {compileSchema} from '../services/schema.mjs';

export class RouteError extends Error {
  constructor(reason) { super(reason); this.name = 'RouteError'; this.code = 'route_invalid'; }
}
const scopeKeys = ['source', 'since', 'until', 'tz'];
export const workspacePaths={requests:'/recording/requests',sessions:'/recording/sessions',snapshots:'/prompts/list',data:'/data/local',connect:'/diagnostics/health',settings:'/settings/display',errors:'/diagnostics/errors',unknowns:'/diagnostics/unknowns',jobs:'/tasks/list',...Object.fromEntries(['search','stats','timing','changes','instructions','tools','compare'].map(view=>[view,'/recording/'+view]))};
export function workspaceRouteView(path){if(path?.startsWith('/settings/'))return 'settings';return Object.entries(workspacePaths).find(([,value])=>value===path)?.[0]||'requests';}
const routes = new Map([
  ...['search','stats','timing','changes','instructions','tools','compare'].map(view=>['/recording/'+view,scopeKeys]),['/tasks/list',[]],
  ['/recording/requests', [...scopeKeys, 'step', 'part']], ['/recording/sessions', [...scopeKeys, 'session']],
  ['/recording/timeline', ['source', 'session', 'step', 'part']], ['/prompts/list', ['snapshot']],
  ['/prompts/compare', ['a_type', 'a', 'b_type', 'b', 'part']],
  ['/diagnostics/errors', scopeKeys], ['/diagnostics/unknowns', scopeKeys], ['/diagnostics/health', ['client']],
  ['/data/local', ['source']], ['/data/sources', ['source']],
  ...['display', 'recording', 'model', 'runtime'].map(name => [`/settings/${name}`, []]),
]);
const utc = compileSchema({type: 'string', format: 'date-time', pattern: 'Z$'});
const sourceId = compileSchema({anyOf: [{enum: ['local', 'all']}, {type: 'string', format: 'uuid'}]});
function check(route, {timezone, validate = {}}) {
  const allowed = routes.get(route.path);
  if (!allowed) throw new RouteError('Unknown workspace path');
  const params = {...route.params};
  for (const [key, value] of Object.entries(params)) {
    if (!allowed.includes(key) || typeof value !== 'string' || !value || value.length > 1024 || /[\u0000-\u001f\u007f]/.test(value) || !value.isWellFormed()) throw new RouteError('Invalid workspace parameter');
    if (!['since', 'until', 'tz'].includes(key) && /[/\\?#]/.test(value)) throw new RouteError('Invalid workspace identifier');
    try { validate[key]?.(value); } catch { throw new RouteError('Identifier does not match its public schema'); }
  }
  if (allowed.includes('source')) { params.source ??= 'local'; try { sourceId(params.source); } catch { throw new RouteError('Invalid source identity'); } }
  if (Boolean(params.since) !== Boolean(params.until)) throw new RouteError('Time boundaries must be supplied together');
  if (params.since) {
    try { utc(params.since); utc(params.until); } catch { throw new RouteError('Time boundaries must use UTC'); }
    if (Date.parse(params.until) <= Date.parse(params.since)) throw new RouteError('Time range is empty or reversed');
  }
  if (allowed.includes('tz')) {
    params.tz ??= timezone;
    if (typeof params.tz !== 'string') throw new RouteError('Display timezone is required');
    try { new Intl.DateTimeFormat('en', {timeZone: params.tz}); } catch { throw new RouteError('Unknown display timezone'); }
  }
  if (params.part && route.path.startsWith('/recording/') && !params.step) throw new RouteError('A part requires a step');
  if (route.path === '/recording/timeline' && !params.session) throw new RouteError('Timeline requires a session');
  if (route.path === '/prompts/compare') {
    for (const side of ['a', 'b']) if (!params[side] || !['step', 'prompt_snapshot'].includes(params[`${side}_type`])) throw new RouteError('Comparison requires two explicit object references');
  }
  return freezeJson({path: route.path, params});
}
export function parseHash(hash, options) {
  if (hash === '' || hash === '#') return Object.freeze({kind: 'restore-workspace'});
  if (typeof hash !== 'string' || hash.length > 4096 || !hash.startsWith('#/') || /%(?![\da-f]{2})/i.test(hash)) throw new RouteError('Malformed workspace address');
  try { decodeURIComponent(hash); } catch { throw new RouteError('Malformed URL encoding'); }
  const [path, query = '', ...extra] = hash.slice(1).split('?');
  if (extra.length || path.includes('%') || query.includes('#')) throw new RouteError('Malformed workspace address');
  const params = {};
  for (const [key, value] of new URLSearchParams(query)) {
    if (Object.hasOwn(params, key)) throw new RouteError('Duplicate workspace parameter');
    Object.defineProperty(params, key, {value, enumerable: true});
  }
  return check({path, params}, options);
}
export function serializeRoute(route, {forShare = false, ...options} = {}) {
  const checked = check(route, options);
  if (forShare && routes.get(checked.path).includes('since') && !checked.params.since) throw new RouteError('Sharing requires the resolved absolute time range');
  const query = new URLSearchParams(checked.params).toString();
  const hash = '#' + checked.path + (query ? '?' + query : '');
  if (hash.length > 4096) throw new RouteError('Workspace address is too long');
  return hash;
}
export function createNavigation({limit = 30} = {}) {
  if (!Number.isSafeInteger(limit) || limit < 1 || limit > 30) throw new TypeError('Navigation history limit must be 1–30');
  let items = [], index = -1;
  return Object.freeze({
    push(snapshot) { items = items.slice(0, index + 1); items.push(freezeJson(snapshot)); if (items.length > limit) items.shift(); index = items.length - 1; },
    replace(snapshot) { if (index < 0) { items = [freezeJson(snapshot)]; index = 0; } else items[index] = freezeJson(snapshot); },
    back() { if (index > 0) index--; return items[index] ?? null; },
    forward() { if (index + 1 < items.length) index++; return items[index] ?? null; },
    current: () => items[index] ?? null,
    safeMirror(options) {
      return freezeJson({index, items: items.map(item => ({hash: serializeRoute(item.route, options), anchor: item.anchor && typeof item.anchor.objectId === 'string' && Number.isSafeInteger(item.anchor.offset) && item.anchor.offset >= 0 ? {objectId: item.anchor.objectId, offset: item.anchor.offset} : null}))});
    },
    clear() { items = []; index = -1; },
  });
}
