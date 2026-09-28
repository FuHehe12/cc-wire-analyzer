// feature_ids: TOOL-09, NFR-08, NFR-09
import {escapeText as e,button} from './html.mjs';
export function instructionsResults(model,t) {
  const data=model.pages[0]?.data;
  if(!data)return '';
  return `<p class="coverage">${t('instructions_limits')}</p><p>${t('instructions_rules')} ${e(data.rules_version)}</p><details><summary>${t('evidence')}</summary><pre>${e(JSON.stringify(data.limitations,null,2))}</pre></details>${model.pages.flatMap(page=>page.data.items).map(item=>`<article class="analysis-row"><h3>${t('instructions_'+item.kind)} · ${e(item.label)}</h3><p>${item.occurrences} ${t('occurrences')} · ${item.step_count} ${t('requests')} · ${item.unicode_chars} ${t('characters')} · ${item.utf8_bytes} B</p><pre>${e(item.preview)}</pre>${item.preview_truncated?`<p>${t('raw_excerpt')}</p>`:''}${button(t('open_source'),'analysis-part',item.read_link,'class="raised" data-query-key="instructions"')}${button(t('group_details'),'analysis-branch',item.details_link,'class="raised" data-query-key="instructions"')}<small class="mono">${e(item.content_hash)}</small></article>`).join('')}`;
}
