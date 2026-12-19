// feature_ids: APP-02, SEQ-05, NFR-08
import {requestColumns,currentDisplay,columnLabels} from '../core/display.mjs';
import {requestRow} from './models.mjs';
import {escapeText as e} from './html.mjs';
import {businessLabel} from './discovery.mjs';
import {fidelityBadge} from './fidelity.mjs';
function cell(step,key,state,t){
  const row=requestRow(step,state.language),star=row.star.value;
  if(key==='annotation')return state.authorized&&state.contracts.has('ui.annotation.save')?`<button type="button" class="star-btn ${star?'is-starred':''}" data-action="star" data-value="${e(step.step_id)}" aria-label="${t(star?'remove_star':'add_star')}">${star?'★':'☆'}</button>`:star?'★':'·';
  if(key==='started_at')return e(new Date(step.started_at).toLocaleTimeString(state.language));
  if(key==='status')return `<span class="status ${e(step.status)}">${e(state.discovery?.vocabulary?businessLabel(state,'status',step.status):row.status.label)}</span>`;
  if(key==='kind')return e(businessLabel(state,'request_kind',step.kind));
  if(key==='duration')return step.duration===null?'—':step.duration<1000?`${Math.round(step.duration)} ms`:`${(step.duration/1000).toFixed(1)} s`;
  // Total input includes cache reads and writes; the uncached part alone is usually a handful of tokens.
  if(key==='usage'){const count=value=>value?.value==null?value?.text??'—':value.value.toLocaleString(state.language);return `${count(row.usage.input_total?.value!=null?row.usage.input_total:row.usage.input)} / ${count(row.usage.output)}`;}
  if(key==='changes')return e(row.parameters.text);
  if(key==='preview')return fidelityBadge(step,t)+e(step.preview||step.step_id);
  return e(step[key]??'—');
}
export function renderRequestTable(rows,window,state,t){
  const columns=requestColumns(state),widths=currentDisplay(state)?.columns.requests.widths||{};
  const spacer=height=>height?`<tr aria-hidden="true" class="spacer"><td colspan="${columns.length}" style="height:${height}px"></td></tr>`:'';
  return `<table class="request-table" role="grid" aria-rowcount="${rows.length+1}" aria-label="${t('requests')}"><colgroup>${columns.map(key=>`<col${widths[key]?` style="width:${widths[key]}px"`:''}>`).join('')}</colgroup><thead><tr>${columns.map(key=>`<th>${t(columnLabels[key]||key)}</th>`).join('')}</tr></thead><tbody>${spacer(window.top)}${rows.slice(window.start,window.end).map((step,index)=>`<tr id="row-${e(step.step_id)}" tabindex="0" data-step="${e(step.step_id)}" data-index="${window.start+index}" data-source="${e(step.source_id)}" aria-rowindex="${window.start+index+2}" aria-selected="${state.selected?.id===step.step_id}">${columns.map(key=>`<td class="${key==='preview'?'preview-cell':key==='upstream'?'upstream-cell':''}" title="${e(['upstream','model','protocol','provider'].includes(key)?step[key]||'':'')}">${cell(step,key,state,t)}</td>`).join('')}</tr>`).join('')}${spacer(window.bottom)}</tbody></table>`;
}
