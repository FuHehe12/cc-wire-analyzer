// feature_ids: PRO-05, APP-02, NFR-08
import {escapeText as e, button} from './html.mjs';
import {partLabel} from './parts.mjs';
import {defaultInlineParts, inlineId, readablePart} from '../services/inline-reader.mjs';
import {inlineError} from './errors.mjs';
import {fidelityNotice, isReconstructed} from './fidelity.mjs';

export function renderContinuous(state,pane,t) {
  const detail=state.readers[pane];
  if(!detail?.ref)return `<section class="reader-sheet"><div class="empty">${t('choose')}</div></section>`;
  if(state.selected&&(detail.ref.id!==state.selected.id||detail.ref.source_id!==state.selected.source_id))return `<section class="reader-sheet"><div class="empty">${t('loading')}</div></section>`;
  const outline=state.cache.get(detail.outlineKey),parts=outline?.data.parts||[],defaults=new Set(defaultInlineParts(parts).map(inlineId));
  const block=(part,index)=>{
    const label=partLabel(part,state.language,index),item=detail.inlineParts?.[inlineId(part)],hidden=!readablePart(part);
    let text='',readError=null;try{text=state.controllers[pane].inlineText(part);}catch(error){readError={code:'contract_error',message:error.message};}
    const value=`${pane}:${index}`,open=defaults.has(inlineId(part))||Boolean(item)||part.direction==='response'&&['text','reasoning','tool_call','tool_use'].includes(part.kind);
    return `<details class="continuous-block" data-inline-block="${e(value)}" ${open?'open':''}><summary><strong>${e(label.identity)}</strong><small>${e(label.size)}</small></summary>
      ${part.kind==='reasoning'?`<p class="muted">${t('returned_thinking')}</p>`:''}
      ${hidden?`<p class="coverage">${t(part.kind==='media'?'kind_media':'visibility_'+(part.field==='signature_ref'?'signature':part.visibility))}</p>`:`${inlineError(item?.error||readError,state,t)}${text?`<pre><span>${e(text)}</span></pre>`:item?.status==='loading'?`<p role="status">${t('loading')}</p>`:part.preview?`<p class="muted">${e(part.preview)}…</p>`:''}
      <div class="read-controls"><small>${t('loaded')} ${item?.readChars||0} / ${item?.totalChars??part.unicode_chars??'—'}</small>${!item||item.status==='error'||item.status==='cancelled'&&!item.next?button(t('read_block'),'inline-read',value,'class="raised"'):''}${item?.next?button(t('more'),'inline-more',value,`class="raised" ${item.status==='loading'?'disabled':''}`):''}${button(t('choose_part'),'part',value,'class="raised"')}</div>`}
      ${part.completeness&&part.completeness!=='complete'?`<small class="coverage">${t('reader_incomplete')}</small>`:''}</details>`;
  };
  const rows=parts.map((part,index)=>({part,index}));
  const current=rows.filter(({part})=>defaults.has(inlineId(part))||part.direction==='response'&&['text','reasoning','tool_call','tool_use','tool_result','media'].includes(part.kind))
    .sort((a,b)=>(a.part.direction==='response')-(b.part.direction==='response') || (a.part.candidate_index??0)-(b.part.candidate_index??0) || (a.part.message_index??0)-(b.part.message_index??0) || (a.part.ordinal??0)-(b.part.ordinal??0));
  const earlier=rows.filter(row=>!current.includes(row));
  return `<section class="reader-sheet continuous-sheet"><header class="reader-header"><strong>${t(pane==='preview'?'quick':pane)}</strong><div class="reader-actions">${pane==='preview'?button(t('full'),'full','','class="raised"'):''}${button(t('choose_part'),'reader-mode',pane,'class="raised"')}${button(t('raw'),'raw',pane,`class="raised" ${isReconstructed(outline?.data.step)?'disabled':''}`)}</div></header>
    ${fidelityNotice(outline?.data.step,t)}${inlineError(detail.error,state,t)}<div class="continuous-body" data-scroll="reader-${pane}">
    ${current.map(({part,index})=>block(part,index)).join('')}${earlier.length?`<details class="earlier-context"><summary>${t('earlier_context')} · ${earlier.length}</summary>${earlier.map(({part,index})=>block(part,index)).join('')}</details>`:''}
    ${!parts.length&&!detail.error?`<p class="empty">${t(detail.outlineStatus==='loading'?'loading':'no_parts')}</p>`:''}${detail.outlineNext?button(t('directory_more'),'directory-more',pane,'class="raised"'):''}</div></section>`;
}
