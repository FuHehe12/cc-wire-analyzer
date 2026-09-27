// feature_ids: PRO-05, SEQ-05, TOOL-02, NFR-08
// Headless reader controller; renderer receives refs and cache keys only.
import {freezeJson, objectRef, stableJson} from '../core/json.mjs';
import {cacheKey} from './cache.mjs';
import {createReadChannel, continuation} from './query.mjs';
import {ContractError} from './schema.mjs';

export function createDetailsController({api, contracts, cache, origin, onChange = () => {}}) {
  const channel = createReadChannel();
  let state = freezeJson({ref: null, status: 'idle', outlineKey: null, part: null, pageKeys: [], readChars: 0, totalChars: null, contentHash: null, complete: false, next: null, error: null});
  let release = [], disposed = false;
  const publish = patch => { state = freezeJson({...state, ...patch}); onChange(state); };
  const clear = () => { release.forEach(fn => fn()); release = []; };
  function keep(page, operation, params, kind = 'structured') {
    const key = cacheKey({operation, params, ref: state.ref, asOf: page.as_of, versions: {snapshot_id: page.snapshot_id}, representation: kind});
    const existing=cache.get(key);
    if(existing){if(stableJson(existing)!==stableJson(page))throw new ContractError('Cached content changed inside one snapshot');}
    else if (!cache.set(key, page, {kind, tags: [`source:${state.ref.source_id}`]})) throw new ContractError('Reader cache budget reached; use bounded download');
    release.push(cache.pin(key)); return key;
  }
  const fail = error => publish({status: 'error', error: {code: error.code || 'connection_unavailable', reason: error.reason ?? null, requestId: error.requestId ?? null}});
  async function loadPart(options, append) {
    const ticket = channel.begin(stableJson({ref: state.ref, part: state.part}));
    publish({status: 'loading', error: null});
    await channel.settle(ticket, signal => api.read('steps.part', {...options, signal}), page => {
      try {
        const data = page.data;
        const previous = cache.get(state.outlineKey);
        const chars = [...data.text].length;
        if (page.snapshot_id !== previous?.snapshot_id || page.as_of !== previous?.as_of || data.part_id !== state.part.part_id || data.field !== state.part.field || data.offset_chars !== (append ? state.readChars : 0) || data.is_last !== (data.offset_chars + chars === data.total_chars) || (!data.is_last && chars === 0)) throw new ContractError('Part page identity or range changed');
        if (append && (data.total_chars !== state.totalChars || data.content_hash !== state.contentHash)) throw new ContractError('Part changed between pages');
        if (data.is_last === Boolean(page.next.page)) throw new ContractError('Text continuation differs from completeness');
        const key = keep(page, 'steps.part', {...options.params, part_id: state.part.part_id, field: state.part.field}, 'text');
        publish({status: data.is_last ? 'ready' : 'partial', pageKeys: [...(append ? state.pageKeys : []), key], readChars: data.offset_chars + chars, totalChars: data.total_chars, contentHash: data.content_hash, complete: data.is_last, next: page.next.page});
      } catch (error) { fail(error); }
    }, fail);
  }
  return Object.freeze({
    snapshot: () => state,
    async open(ref, {snapshotId = null, direction = null} = {}) {
      if (disposed) throw new Error('Reader is disposed');
      const fixed = objectRef(ref);
      if (fixed.type !== 'step') throw new ContractError('Reader requires a step reference');
      if (direction !== null && !['request', 'response'].includes(direction)) throw new ContractError('Unknown body direction');
      const ticket = channel.begin(stableJson(fixed)); clear();
      publish({ref: fixed, status: 'loading', outlineKey: null, part: null, pageKeys: [], readChars: 0, totalChars: null, contentHash: null, complete: false, next: null, error: null});
      const params = {source: fixed.source_id, view: 'outline', ...(snapshotId ? {snapshot_id: snapshotId} : {})};
      await channel.settle(ticket, async signal => {
        const page = await api.read('steps.get', {path: {id: fixed.id}, params, signal});
        if (!direction) return page;
        const directed = await api.read(`steps.${direction}`, {path: {id: fixed.id}, params: {snapshot_id: page.snapshot_id}, signal});
        if (directed.snapshot_id !== page.snapshot_id || directed.data.step_id !== fixed.id || directed.data.direction !== direction) throw new ContractError('Direction belongs to another object');
        return {...page, data: {...page.data, parts: directed.data.parts}};
      }, page => {
        try {
          if (page.data.step.step_id !== fixed.id || page.data.step.source_id !== fixed.source_id) throw new ContractError('Outline belongs to another object');
          const key = keep(page, 'steps.get', {...params, direction: direction || 'all'});
          publish({outlineKey: key, status: page.data.pending || !page.coverage.complete ? 'partial' : 'ready'});
        } catch (error) { fail(error); }
      }, fail);
    },
    async select(partId, field) {
      const outline = cache.get(state.outlineKey);
      const part = outline?.data.parts.find(item => item.part_id === partId && item.field === field);
      if (!part) throw new ContractError('Select a part from the current outline');
      const options = continuation(contracts, 'steps.part', part.read_link, origin);
      if (options.path.id !== state.ref.id || options.path.part !== partId || options.params.field !== field || options.params.snapshot_id !== outline.snapshot_id) throw new ContractError('Descriptor points to another object');
      // Keep only the outline pin when selecting another part.
      release.slice(1).forEach(fn => fn()); release = release.slice(0, 1);
      publish({part, pageKeys: [], readChars: 0, totalChars: null, contentHash: null, complete: false, next: null});
      await loadPart(options, false);
    },
    async more() {
      if (state.status === 'loading' || !state.next) return false;
      const options = continuation(contracts, 'steps.part', state.next, origin);
      const outline = cache.get(state.outlineKey);
      if (options.path.id !== state.ref.id || options.path.part !== state.part.part_id || options.params.field !== state.part.field || options.params.snapshot_id !== outline?.snapshot_id || options.params.offset_chars !== state.readChars) throw new ContractError('Continuation changes the active text part');
      await loadPart(options, true); return true;
    },
    loadedText({requireComplete = false} = {}) {
      if (requireComplete && !state.complete) throw new ContractError('Cannot copy an incomplete text part');
      return state.pageKeys.map(key => { const page = cache.get(key); if (!page) throw new ContractError('Reader page was invalidated'); return page.data.text; }).join('');
    },
    dispose() { disposed = true; channel.dispose(); clear(); },
  });
}
