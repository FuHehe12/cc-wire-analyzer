// feature_ids: PRO-06, NFR-08, NFR-09
import {escapeText as e,button} from './html.mjs';
export function renderSpecial(special,t){
  if(!special)return '';
  const part=(ref,label)=>ref?button(`${label} · ${ref.unicode_chars??'—'} ${t('characters')}`,'special-part',ref.read_link,'class="raised"'):'';
  return `<details class="special-summary" open><summary>${t('special_security')}</summary><p>${t('special_display_only')}</p><dl>${['action','verdict','severity','parse_state'].map(key=>`<dt>${t('special_'+key)}</dt><dd>${e(special[key]??'—')}</dd>`).join('')}</dl>${part(special.arguments,t('parameters'))}${special.reasons.map(ref=>part(ref,t('special_reason'))).join('')}<h3>${t('special_materials')}</h3>${special.sent_materials.map(item=>`<article><strong>${e(item.kind)}</strong> · ${item.unicode_chars??'—'} ${t('characters')} · ${item.utf8_bytes??'—'} B${item.entry_count!==null?` · ${item.entry_count}`:''}${item.read_link?button(t('open_source'),'special-part',item.read_link,'class="raised"'):''}<pre>${e(JSON.stringify(item.source_ref,null,2))}</pre></article>`).join('')}<details><summary>${t('source_refs')} ${special.source_refs.length} / ${special.source_refs_total}</summary>${special.source_refs_truncated?`<p>${t('refs_partial')}</p>`:''}<pre>${e(JSON.stringify(special.source_refs,null,2))}</pre></details><small>${e(special.detector_version)}</small></details>`;
}
