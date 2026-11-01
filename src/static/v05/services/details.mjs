// feature_ids: PRO-05, SEQ-05, TOOL-02, NFR-08
// Headless reader controller; renderer receives refs and cache keys only.
import {freezeJson, objectRef, stableJson} from '../core/json.mjs';
import {cacheKey} from './cache.mjs';
import {createReadChannel, continuation, textContinuation} from './query.mjs';
import {ContractError} from './schema.mjs';
import {createInlineReader} from './inline-reader.mjs';

export function createDetailsController({api, contracts, cache, origin, onChange = () => {}}) {
  const channel = createReadChannel(), outlineChannel = createReadChannel();
  const empty = {ref: null, status: 'idle', outlineKey: null, outlineNext: null, outlineStatus: 'idle', outlineOperation: 'steps.get', part: null, pageKeys: [], readChars: 0, totalChars: null, contentHash: null, complete: false, next: null, error: null};
  let state = freezeJson({...empty, inlineParts: {}});
  let release = [], disposed = false;
  const publish = patch => { state = freezeJson({...state, ...patch}); onChange(state); };
  const clear = () => { inline.clear(); release.forEach(fn => fn()); release = []; };
  const inline = createInlineReader({api,contracts,cache,origin,snapshot:()=>state,publish});
  function keep(page, operation, params, kind = 'structured') {
    const key = cacheKey({operation, params, ref: state.ref, asOf: page.as_of, versions: {snapshot_id: page.snapshot_id}, representation: kind});
    const existing=cache.get(key);
    if(existing){if(stableJson(existing)!==stableJson(page))throw new ContractError('Cached content changed inside one snapshot');}
    else if (!cache.set(key, page, {kind, tags: [`source:${state.ref.source_id}`]})) throw new ContractError('Reader cache budget reached; use bounded download');
    release.push(cache.pin(key)); return key;
  }
  const fail = error => publish({status: 'error', error: {code: error.code || 'connection_unavailable', message: error.envelope?.error.message || error.message || null, reason: error.reason ?? null, requestId: error.envelope?.request_id || error.requestId || null, envelope:error.envelope||null, status:error.status||null}});
  function keepOutline(page, params) {
    const key = keep(page, state.outlineOperation, params);
    const pin = release.pop();
    release.shift()?.(); release.unshift(pin);
    return key;
  }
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
        if (data.is_last === Boolean(textContinuation(page))) throw new ContractError('Text continuation differs from completeness');
        const key = keep(page, 'steps.part', {...options.params, part_id: state.part.part_id, field: state.part.field}, 'text');
        publish({status: data.is_last ? 'ready' : 'partial', pageKeys: [...(append ? state.pageKeys : []), key], readChars: data.offset_chars + chars, totalChars: data.total_chars, contentHash: data.content_hash, complete: data.is_last, next: textContinuation(page)});
      } catch (error) { fail(error); }
    }, fail);
  }
  return Object.freeze({
    snapshot: () => state,
    reset() { channel.cancel(); outlineChannel.cancel(); clear(); publish({...empty,inlineParts:{}}); },
    restore(saved) {
      if(disposed||!saved?.outlineKey||![saved.outlineKey,...saved.pageKeys,...Object.values(saved.inlineParts||{}).flatMap(p=>p.pageKeys||[])].every(key=>cache.get(key)))return false;
      channel.cancel();outlineChannel.cancel();clear();
      release=[saved.outlineKey,...saved.pageKeys].map(key=>cache.pin(key));inline.restore(saved.inlineParts);
      const inlineParts=Object.fromEntries(Object.entries(saved.inlineParts||{}).map(([key,part])=>[key,part.status==='loading'?{...part,status:'cancelled'}:part]));
      publish({...saved,inlineParts,status:saved.status==='loading'?'cancelled':saved.status,outlineStatus:saved.outlineStatus==='loading'?'cancelled':saved.outlineStatus});return true;
    },
    async open(ref, {snapshotId = null, direction = null} = {}) {
      if (disposed) throw new Error('Reader is disposed');
      const fixed = objectRef(ref);
      if (fixed.type !== 'step') throw new ContractError('Reader requires a step reference');
      if (direction !== null && !['request', 'response'].includes(direction)) throw new ContractError('Unknown body direction');
      channel.cancel(); const ticket = outlineChannel.begin(stableJson(fixed)); clear();
      publish({ref: fixed, status: 'loading', outlineKey: null, outlineNext: null, outlineStatus: 'loading', outlineOperation: direction ? `steps.${direction}` : 'steps.get', part: null, pageKeys: [], readChars: 0, totalChars: null, contentHash: null, complete: false, next: null, error: null, inlineParts:{}});
      // A list snapshot already fixes the source scope (often 'local'); sending the step's concrete
      // source id as well changes that scope and the server answers cursor_mismatch
      // (issue 261013_界面复查与重新设计). The source check on the returned step still applies.
      const params = snapshotId ? {view: 'outline', snapshot_id: snapshotId} : {source: fixed.source_id, view: 'outline'};
      await outlineChannel.settle(ticket, async signal => {
        const page = await api.read('steps.get', {path: {id: fixed.id}, params, signal});
        if (!direction) return page;
        const directed = await api.read(`steps.${direction}`, {path: {id: fixed.id}, params: {snapshot_id: page.snapshot_id}, signal});
        if (directed.snapshot_id !== page.snapshot_id || directed.as_of !== page.as_of || directed.data.step_id !== fixed.id || directed.data.direction !== direction) throw new ContractError('Direction belongs to another object');
        return {...directed, data: {...page.data, parts: directed.data.parts}};
      }, page => {
        try {
          if (page.data.step.step_id !== fixed.id || page.data.step.source_id !== fixed.source_id) throw new ContractError('Outline belongs to another object');
          const key = keepOutline(page, {...params, direction: direction || 'all'});
          publish({outlineKey: key, outlineNext: page.next.page, outlineStatus: 'ready', status: page.data.pending || !page.coverage.complete ? 'partial' : 'ready'});
        } catch (error) {publish({outlineStatus:'error'});fail(error);}
      }, error => {publish({outlineStatus:'error'});fail(error);});
    },
    async moreOutline() {
      if (!state.outlineNext || state.outlineStatus === 'loading') return false;
      const operation = state.outlineOperation, options = continuation(contracts, operation, state.outlineNext, origin);
      if (options.path.id !== state.ref.id) throw new ContractError('Directory continuation changes the object');
      const ticket = outlineChannel.begin(stableJson(state.ref));
      publish({outlineStatus: 'loading', error: null});
      await outlineChannel.settle(ticket, signal => api.read(operation, {...options, signal}), page => {
        try {
          const previous = cache.get(state.outlineKey);
          if (!previous || page.snapshot_id !== previous.snapshot_id || page.as_of !== previous.as_of || (page.data.step?.step_id || page.data.step_id) !== state.ref.id) throw new ContractError('Directory snapshot changed');
          if (operation !== 'steps.get' && page.data.direction !== operation.split('.')[1]) throw new ContractError('Directory direction changed');
          const ids = new Set(previous.data.parts.map(part => stableJson([part.part_id, part.field])));
          for (const part of page.data.parts) { const id = stableJson([part.part_id, part.field]); if (ids.has(id)) throw new ContractError('Directory repeated a content part'); ids.add(id); }
          if (page.next.page && !page.data.parts.length) throw new ContractError('Directory continuation made no progress');
          const merged = {...page, data: {...previous.data, parts: [...previous.data.parts, ...page.data.parts]}};
          const key = keepOutline(merged, options.params);
          publish({outlineKey: key, outlineNext: page.next.page, outlineStatus: 'ready'});
        } catch (error) { publish({outlineStatus: 'error'}); fail(error); }
      }, error => { publish({outlineStatus: 'error'}); fail(error); });
      return true;
    },
    cancelOutline() { outlineChannel.cancel(); publish({outlineStatus: 'cancelled',...(!state.outlineKey?{status:'cancelled'}:{})}); },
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
    readDefault: () => inline.defaults(),
    readInline(part,append=false) { if(disposed)throw new Error('Reader is disposed');return inline.load(part,append); },
    inlineText: part => inline.text(part),
    dispose() { disposed = true; channel.dispose(); outlineChannel.dispose(); clear(); },
  });
}
