// feature_ids: SEQ-04, PRO-07, NFR-10
import {escapeText as e,button} from './html.mjs';
const label=(value,t)=>{try{return t(`timing_${value}`);}catch{return value||'—';}};
export function timingResults(model,t) {
  const data=model.pages.flatMap(page=>page.data.rows.map(row=>({row,dictionaries:page.data.dictionaries})));if(!data.length)return '';
  return `<p class="muted">${t('timing_limits')}</p><div class="table-scroll"><table class="data-table"><thead><tr>${model.pages[0].data.columns.map(key=>`<th>${e(label(key,t))}</th>`).join('')}</tr></thead><tbody>${data.map(({row,dictionaries})=>`<tr>${row.map((value,index)=>`<td>${index===0?button(`…${value.slice(-12)}`,'analysis-step',value,'data-query-key="timing" class="raised"'):index===1||index===2?e(label(dictionaries.states[value],t)):index===8?value.map(code=>e(label(dictionaries.missing_reasons[code],t))).join(' · '):Array.isArray(value)?value.map(v=>v??'—').join(' / '):value??'—'}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}
export function changesResults(model,t) {
  return model.pages.flatMap(page=>changeRows(page.data)).map(step=>`<article class="analysis-row"><header>${button(`…${step.step_id.slice(-12)}`,'analysis-step',step.step_id,'data-query-key="changes" class="raised"')}</header><p>${t('system')} · ${label(step.system_change,t)} · ${t('tool_definitions')} · ${label(step.tools_change,t)}</p><p>${t('parameters')} · ${label(step.parameter_changes.state,t)} · ${e(step.parameter_changes.changed_names.join(', '))}</p><p>${t('reasoning')} · ${e(label(step.reasoning_presence,t))} · ${step.reasoning_plain_chars??'—'} ${t('characters')}</p>${step.parameter_changes.compared_step_id?`<small class="mono">${t('compared_step')} ${e(step.parameter_changes.compared_step_id)}</small>`:''}</article>`).join('');
}

export function changeRows(table) {
  const states=new Set(['capture_state','parse_state','reasoning_presence','system_change','tools_change','parameter_state']);
  return table.rows.map(row=>{
    const step=Object.fromEntries(table.columns.map((key,index)=>[key,row[index]===null?null:states.has(key)?table.dictionaries.states[row[index]]:key==='step_id'||key==='compared_step_id'?table.dictionaries.step_ids[row[index]]:row[index]]));
    return {...step,parameter_changes:{state:step.parameter_state,changed_names:step.changed_names,compared_step_id:step.compared_step_id}};
  });
}
