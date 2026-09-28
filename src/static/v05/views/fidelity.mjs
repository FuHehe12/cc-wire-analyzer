// feature_ids: REC-03, PRO-05, NFR-08
import {escapeText as e} from './html.mjs';
export const isReconstructed=step=>step?.fidelity==='reconstructed';
export function fidelityLabel(step,t){return t(step?.limitations?.includes('from_0.4')?'legacy_reconstructed':'reconstructed');}
export function fidelityBadge(step,t){return isReconstructed(step)?`<span class="fidelity-badge" title="${e(t('legacy_http_missing'))}">${e(fidelityLabel(step,t))}</span> `:'';}
export function fidelityNotice(step,t){
  if(!isReconstructed(step))return '';
  const extra=(step.limitations||[]).filter(value=>!['from_0.4','http_bytes_not_recorded','arrival_times_not_recorded'].includes(value));
  return `<aside class="coverage fidelity-notice" aria-label="${e(fidelityLabel(step,t))}"><strong>${e(fidelityLabel(step,t))}</strong> · ${e(t('legacy_http_missing'))}<br>${e(t('reconstructed_no_raw'))}${extra.length?`<br>${extra.map(e).join(' · ')}`:''}</aside>`;
}
