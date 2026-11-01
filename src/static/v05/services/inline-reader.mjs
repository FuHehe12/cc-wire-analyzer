// feature_ids: PRO-05, APP-02, NFR-08
// Each block stays in its outline snapshot, with bounded pages and cache pins.
import {stableJson} from '../core/json.mjs';
import {cacheKey} from './cache.mjs';
import {continuation, textContinuation, createReadChannel} from './query.mjs';
import {ContractError} from './schema.mjs';

export const inlineId = part => stableJson([part.part_id, part.field]);
export const readablePart = part => part.kind !== 'media' && part.field !== 'signature_ref' && !['encrypted','redacted','signature'].includes(part.visibility);
export function defaultInlineParts(parts) {
  const content = parts.filter(p => ['text','reasoning','thinking','tool_call','tool_use','tool_result'].includes(p.kind));
  const last = Math.max(-1, ...content.filter(p => p.direction === 'request' && p.role === 'user').map(p => p.message_index ?? -1));
  return content.filter(p => readablePart(p) && (p.direction === 'response' || p.is_new_input ||
    p.direction === 'request' && p.role === 'user' && p.message_index === last)).slice(0, 8);
}
export function createInlineReader({api, contracts, cache, origin, snapshot, publish}) {
  const channels = new Map(), pins = new Map(); let epoch = 0;
  const change = (id, value) => publish({inlineParts: {...snapshot().inlineParts, [id]: value}});
  function clear() { epoch++; for (const c of channels.values()) c.dispose(); channels.clear(); for(const release of pins.values()) release(); pins.clear(); }
  async function load(part, append = false) {
    const state = snapshot(), outline = cache.get(state.outlineKey);
    if (!outline || !outline.data.parts.some(p => inlineId(p) === inlineId(part))) throw new ContractError('Block is absent from the current outline');
    if (!readablePart(part)) return false;
    const id = inlineId(part), before = state.inlineParts?.[id];
    if (before?.status === 'loading' || append && !before?.next) return false;
    const options = continuation(contracts, 'steps.part', append ? before.next : part.read_link, origin);
    if (options.path.id !== state.ref.id || options.path.part !== part.part_id || options.params.field !== part.field || options.params.snapshot_id !== outline.snapshot_id) throw new ContractError('Block link changes the current object');
    const channel = channels.get(id) || createReadChannel(); channels.set(id, channel);
    const ticket = channel.begin(id), currentEpoch = epoch;
    change(id, {...(append ? before : {pageKeys: [], readChars: 0}), status: 'loading', error: null});
    await channel.settle(ticket, signal => api.read('steps.part', {...options, signal}), page => {
      if (currentEpoch !== epoch) return;
      try {
        const d = page.data, count = [...d.text].length, offset = append ? before.readChars : 0;
        if (page.snapshot_id !== outline.snapshot_id || page.as_of !== outline.as_of || d.part_id !== part.part_id || d.field !== part.field || d.offset_chars !== offset ||
            d.is_last !== (offset + count === d.total_chars) || !d.is_last && count === 0 || d.is_last === Boolean(textContinuation(page))) throw new ContractError('Block page identity or range changed');
        if (append && (before.totalChars !== d.total_chars || before.contentHash !== d.content_hash)) throw new ContractError('Block changed between pages');
        const key = cacheKey({operation:'steps.part', params:{...options.params,part_id:part.part_id}, ref:state.ref, versions:{snapshot_id:page.snapshot_id}, asOf:page.as_of, representation:'text'});
        const existing = cache.get(key);
        if (existing && stableJson(existing) !== stableJson(page)) throw new ContractError('Block changed inside one snapshot');
        if (!existing && !cache.set(key,page,{kind:'text',tags:[`source:${state.ref.source_id}`]})) throw new ContractError('Reader cache budget reached; use the original reader or download');
        if (!pins.has(key)) pins.set(key,cache.pin(key));
        change(id, {status:d.is_last?'ready':'partial', pageKeys:[...(append?before.pageKeys:[]),key], readChars:offset+count,
          totalChars:d.total_chars,contentHash:d.content_hash,next:textContinuation(page),complete:d.is_last,error:null});
      } catch (error) { change(id,{...snapshot().inlineParts[id],status:'error',error:{code:error.code||'contract_error',message:error.message}}); }
    }, error => { if(currentEpoch===epoch) change(id,{...snapshot().inlineParts[id],status:'error',error:{code:error.code||'connection_unavailable',message:error.message}}); });
    return true;
  }
  return {
    clear, load,
    async defaults() { const currentEpoch=epoch,outline=cache.get(snapshot().outlineKey);
      for(const part of defaultInlineParts(outline?.data.parts||[])) { if(currentEpoch!==epoch) break; if(!snapshot().inlineParts?.[inlineId(part)]) await load(part); }
    },
    text(part) { return (snapshot().inlineParts?.[inlineId(part)]?.pageKeys||[]).map(key=>{
      const page=cache.get(key);if(!page)throw new ContractError('Block page was invalidated');return page.data.text;
    }).join(''); },
    restore(parts) { for(const item of Object.values(parts||{}))for(const key of item.pageKeys||[])if(!pins.has(key))pins.set(key,cache.pin(key)); },
  };
}
