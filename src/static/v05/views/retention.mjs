// feature_ids: APP-02, REC-06, NFR-08
import {escapeText as e,button} from './html.mjs';
export function renderAnnotationImpact(impact,t){
  if(!impact)return '';
  const parts=['stars','step_notes','thread_notes'].map(key=>{
    const count=impact[key];
    return `${t('affected_'+key)} ${Number.isSafeInteger(count)&&count>=0?count:t('affected_unknown')}`;
  });
  return `<p class="annotation-impact">${parts.join(' · ')}</p>`;
}
export function renderRetention(state,t){const model=state.retention;if(!state.authorized||!model?.draft)return '';const props=state.contracts.get('ui.config.save').spec.input_schema.properties.changes.properties.retention.properties,preview=model.preview;return `<section class="form-sheet"><form id="retention-form"><h2>${t('retention_policy')}</h2><p>${t('retention_help')}</p><p>${t('cache_days_help')}</p><div class="preferences">${['retention_days','cache_days'].map(key=>`<label>${t(key==='retention_days'?'raw_retention_days':key)}<input type="number" id="${key}" min="${props[key].minimum}" max="${props[key].maximum}" step="1" required value="${e(model.draft[key])}"></label>`).join('')}</div><p role="status">${model.dirty?t('dirty'):model.saved?t('saved'):''}</p>${model.error?`<p class="error">${e(model.error.code)} · ${e(model.error.reason||'')}</p>`:''}<button class="primary" type="submit" ${model.busy?'disabled':''}>${t(model.busy?'loading':'save')}</button>${button(t('retention_rebase'),'retention-reload','','class="raised"')}</form>${preview?`<section id="retention-preview" class="analysis-branch" role="group" aria-label="${t('retention_preview')}"><h3>${t('retention_preview')}</h3><p>${t('retention_affected')} ${preview.count} · ${preview.bytes} B</p>${renderAnnotationImpact(preview.annotation_impact,t)}<p>${e(preview.first_day||'—')} → ${e(preview.last_day||'—')}</p><p>${t('retention_delete_notice')}</p><p>${t('retention_expired')} ${e(new Date(preview.expires_at/1000).toLocaleString(state.language))}</p>${button(t('retention_confirm'),'retention-confirm','',`class="primary" ${model.busy?'disabled':''}`)}${button(t('dismiss'),'retention-dismiss','',`class="raised" ${model.busy?'disabled':''}`)}</section>`:''}</section>`;}
