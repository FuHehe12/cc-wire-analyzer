// feature_ids: APP-02, PRO-05, SEQ-05, REC-07, NFR-08
// Reducers store references and page metadata, never full response bodies or tokens.
import {freezeJson, stableJson, objectRef} from './json.mjs';

const queryEmpty = () => ({key: null, epoch: 0, status: 'idle', asOf: null, coverage: null, pages: [], next: null, snapshotId: null, queryContext: {annotation_revision: null}, error: null, changeNotice: null});
const readerEmpty = () => ({ref: null, partId: null, version: null, epoch: 0, status: 'idle', cacheKeys: [], ranges: [], anchor: null, expanded: [], error: null});
export function initialState() {
  return {scope: null, query: queryEmpty(), reader: readerEmpty(), selection: {stepRef: null, bulkIds: [], compare: {a: null, b: null}}, timeline: {sessionRef: null, expandedTurns: [], visibleLanes: [], zoom: 100, anchor: null, temporary: null}, runtime: {bootId: null, runtimeRevision: null, catalogRevision: null, configRevision: null, recordingSessions: [], connection: 'disconnected'}, controller: {id: null, ownedRecordingIds: []}, deletion: null, settings: {}, jobs: {byId: {}, order: [], unreadIds: []}};
}
const sameTicket = (current, ticket) => ticket && current.key === ticket.key && current.epoch === ticket.epoch;
const readerMatches = (reader, ticket) => ticket && reader.epoch === ticket.epoch && stableJson(reader.ref) === stableJson(ticket.ref) && reader.partId === ticket.partId && reader.version === ticket.version;
function failure(value) { return freezeJson({code: value.code, requestId: value.requestId ?? null}); }
function queryStatus(meta) {
  if (!meta.coverage.complete || meta.coverage.pending > 0 || meta.coverage.unavailable > 0 || meta.coverage.partial > 0) return 'partial';
  return meta.itemIds.length ? 'ready' : 'empty';
}
export function reducer(state, action) {
  switch (action.type) {
    case 'scope/applied': return {...state, scope: freezeJson(action.scope), query: {...queryEmpty(), epoch: state.query.epoch + 1}, selection: {...state.selection, bulkIds: []}};
    case 'query/started': {
      const keep = state.query.key === action.key && action.refresh === true;
      return {...state, query: {...(keep ? state.query : queryEmpty()), key: action.key, epoch: state.query.epoch + 1, status: keep && state.query.pages.length ? 'refreshing' : 'loading', error: null}};
    }
    case 'query/received': {
      if (!sameTicket(state.query, action.ticket)) return state;
      const meta = action.page;
      if (!Array.isArray(meta.itemIds) || typeof meta.cacheKey !== 'string') throw new TypeError('Store pages require IDs and a cache key');
      if (action.append && state.query.pages.length && (meta.snapshotId !== state.query.snapshotId || meta.asOf !== state.query.asOf)) return {...state, query: {...state.query, status: 'stale-error', error: {code: 'cursor_mismatch', requestId: null}}};
      const page = {cacheKey: meta.cacheKey, itemIds: [...meta.itemIds]};
      const pages = action.append ? [...state.query.pages, page] : [page];
      return {...state, query: {...state.query, pages, status: queryStatus({...meta, itemIds: pages.flatMap(p => p.itemIds)}), asOf: meta.asOf, coverage: meta.coverage, next: meta.next, snapshotId: meta.snapshotId, queryContext: {annotation_revision: meta.annotationRevision ?? null}, error: null}};
    }
    case 'query/failed':
      return sameTicket(state.query, action.ticket) ? {...state, query: {...state.query, status: state.query.pages.length ? 'stale-error' : 'error', error: failure(action.error)}} : state;
    case 'query/cancelled':
      return sameTicket(state.query, action.ticket) ? {...state, query: {...state.query, status: state.query.pages.length ? queryStatus({coverage: state.query.coverage, itemIds: state.query.pages.flatMap(p => p.itemIds)}) : 'idle', error: null}} : state;
    case 'query/changes':
      return sameTicket(state.query, action.ticket) ? {...state, query: {...state.query, changeNotice: freezeJson(action.counts)}} : state;
    case 'reader/opened': {
      const ref = objectRef(action.ref);
      return {...state, reader: {...readerEmpty(), ref, partId: action.partId, version: action.version ?? null, epoch: state.reader.epoch + 1, status: 'loading'}, selection: {...state.selection, stepRef: ref}};
    }
    case 'reader/received': {
      if (!readerMatches(state.reader, action.ticket)) return state;
      return {...state, reader: {...state.reader, status: action.complete ? 'ready' : 'partial', cacheKeys: [...state.reader.cacheKeys, action.cacheKey], ranges: [...state.reader.ranges, freezeJson(action.range)], error: null}};
    }
    case 'reader/failed':
      return readerMatches(state.reader, action.ticket) ? {...state, reader: {...state.reader, status: 'error', error: failure(action.error)}} : state;
    case 'reader/anchor': return {...state, reader: {...state.reader, anchor: freezeJson(action.anchor)}};
    case 'selection/bulk': return {...state, selection: {...state.selection, bulkIds: [...new Set(action.ids)]}};
    case 'compare/set': {
      if (!['a', 'b'].includes(action.side)) throw new TypeError('Explicit comparison side is required');
      return {...state, selection: {...state.selection, compare: {...state.selection.compare, [action.side]: objectRef(action.ref)}}};
    }
    case 'timeline/located':
      return {...state, timeline: {...state.timeline, sessionRef: objectRef(action.sessionRef), anchor: action.anchor, temporary: state.timeline.temporary || freezeJson({scope: state.scope, timeline: {...state.timeline, temporary: null}, readerAnchor: state.reader.anchor})}};
    case 'timeline/restored': {
      const previous = state.timeline.temporary;
      return previous ? {...state, scope: previous.scope, timeline: previous.timeline, reader: {...state.reader, anchor: previous.readerAnchor}} : state;
    }
    case 'delete/previewed': return {...state, deletion: {preview: freezeJson(action.preview), status: 'ready', error: null}};
    case 'delete/expired': return state.deletion ? {...state, deletion: {...state.deletion, status: 'expired'}} : state;
    case 'delete/started': return state.deletion?.status === 'ready' ? {...state, deletion: {...state.deletion, status: 'submitting'}} : state;
    case 'delete/finished': return state.deletion ? {...state, deletion: {...state.deletion, status: 'finished', result: freezeJson(action.result)}} : state;
    case 'settings/loaded': {
      const previous = state.settings[action.group];
      if (previous && action.revision < previous.revision) return state;
      if (previous?.dirtyKeys.length && !action.discardDraft) return {...state, settings: {...state.settings, [action.group]: {...previous, incoming: freezeJson({revision: action.revision, value: action.value})}}};
      return {...state, settings: {...state.settings, [action.group]: {baseline: freezeJson(action.value), draft: freezeJson(action.value), revision: action.revision, epoch: (previous?.epoch || 0) + 1, dirtyKeys: [], saving: false, error: null, incoming: null}}};
    }
    case 'settings/edited': {
      const group = state.settings[action.group];
      if (!group || group.saving) return state;
      const draft = {...group.draft, ...freezeJson(action.patch)};
      const dirtyKeys = Object.keys(draft).filter(key => !Object.hasOwn(group.baseline, key) || stableJson(draft[key]) !== stableJson(group.baseline[key]));
      return {...state, settings: {...state.settings, [action.group]: {...group, draft, dirtyKeys}}};
    }
    case 'settings/saving': {
      const group = state.settings[action.group];
      return group && !group.saving ? {...state, settings: {...state.settings, [action.group]: {...group, saving: true, error: null}}} : state;
    }
    case 'settings/conflict': {
      const group = state.settings[action.group];
      return group && action.ticket?.epoch === group.epoch && action.ticket.revision === group.revision ? {...state, settings: {...state.settings, [action.group]: {...group, saving: false, error: {code: 'revision_conflict', requestId: action.requestId ?? null}, incoming: freezeJson(action.current)}}} : state;
    }
    case 'settings/failed': {
      const group = state.settings[action.group];
      if (!group || !group.saving || action.ticket?.epoch !== group.epoch || action.ticket.revision !== group.revision) return state;
      return {...state, settings: {...state.settings, [action.group]: {...group, saving: false, error: failure(action.error)}}};
    }
    case 'settings/saved': {
      const group = state.settings[action.group];
      if (!group || !group.saving || action.ticket?.epoch !== group.epoch || action.ticket.revision !== group.revision) return state;
      return reducer(state, {type: 'settings/loaded', group: action.group, value: action.value, revision: action.revision, discardDraft: true});
    }
    case 'jobs/received': {
      const job = freezeJson(action.job);
      if (typeof job.job_id !== 'string' || !Number.isSafeInteger(job.revision) || !Number.isSafeInteger(job.updated_at) || job.updated_at < 0) throw new TypeError('Job identity and revision are required');
      const previous = state.jobs.byId[job.job_id];
      if (previous && job.revision <= previous.revision) return state;
      const terminal = ['succeeded', 'failed', 'cancelled', 'interrupted'].includes(job.state);
      return {...state, jobs: {byId: {...state.jobs.byId, [job.job_id]: job}, order: previous ? state.jobs.order : [...state.jobs.order, job.job_id], unreadIds: terminal ? [...new Set([...state.jobs.unreadIds, job.job_id])] : state.jobs.unreadIds}};
    }
    case 'jobs/seen': return {...state, jobs: {...state.jobs, unreadIds: state.jobs.unreadIds.filter(id => id !== action.id)}};
    case 'runtime/received': {
      const value = action.runtime;
      if (state.runtime.bootId === value.boot_id && value.runtime_revision < state.runtime.runtimeRevision) return state;
      const restarted = state.runtime.bootId !== null && state.runtime.bootId !== value.boot_id;
      return {...state, runtime: {bootId: value.boot_id, runtimeRevision: value.runtime_revision, catalogRevision: value.catalog_revision, configRevision: value.config_revision, recordingSessions: freezeJson(value.recording_sessions), connection: 'connected'}, controller: restarted ? {id: null, ownedRecordingIds: []} : state.controller, query: restarted ? {...state.query, epoch: state.query.epoch + 1, status: state.query.pages.length ? 'stale-error' : 'idle', error: {code: 'cursor_expired', requestId: null}} : state.query, reader: restarted ? {...state.reader, epoch: state.reader.epoch + 1, status: state.reader.ref ? 'error' : 'idle', error: {code: 'cursor_expired', requestId: null}} : state.reader};
    }
    case 'controller/attached': return {...state, controller: {id: action.id, ownedRecordingIds: []}};
    case 'controller/recording-started': {
      if (action.ownerId !== state.controller.id) return state;
      return {...state, controller: {...state.controller, ownedRecordingIds: [...new Set([...state.controller.ownedRecordingIds, action.id])]}};
    }
    case 'controller/detached': return {...state, controller: {id: null, ownedRecordingIds: []}};
    default: throw new TypeError(`Unknown state action: ${action.type}`);
  }
}
export const queryTicket = state => freezeJson({key: state.query.key, epoch: state.query.epoch});
export const readerTicket = state => freezeJson({ref: state.reader.ref, partId: state.reader.partId, version: state.reader.version, epoch: state.reader.epoch});
export const settingsTicket = (state, group) => freezeJson({epoch: state.settings[group].epoch, revision: state.settings[group].revision});
