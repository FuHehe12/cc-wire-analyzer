// feature_ids: APP-02, REC-04, REC-09, TOOL-07, NFR-08
import {escapeText as e, button} from './html.mjs';
import {discoveryItems, discoveryFacets, termLabel} from '../services/discovery.mjs';
import {rangePresets, activePreset} from '../core/range-presets.mjs';
import {activeFilterEntries} from '../core/filter-chips.mjs';
const facetItems = (facet, fields) => {
  const selected = Array.isArray(fields[facet.field]) ? fields[facet.field] : fields[facet.field] ? [fields[facet.field]] : [];
  return [...facet.items, ...selected.filter(value => !facet.items.some(item => item.value === value)).map(value => ({value, count: null}))];
};
const b = (label, action, value = '', extra = '') => button(label, action, value, `class="raised" ${extra}`);
export function discoveryStatus(model, key, t) {
  if (!model) return '';
  return `${['loading', 'preparing'].includes(model.status) ? `<p role="status">${t(model.status === 'preparing' ? 'preparing' : 'loading')}${b(t('cancel'), 'discovery-cancel', key)}</p>` : ''}${model.error ? `<p class="error">${e(model.error.code)} · ${e(model.error.reason || '')}</p>` : ''}${model.next ? b(t('more'), 'discovery-more', key) : ''}`;
}
function sourceSelect(state, t) {
  const fields = state.filters, sources = discoveryItems(state.discovery, 'sources');
  return `<select id="source-scope" aria-label="${t('data_source')}">${[['local', t('local_source')], ['all', t('all_sources')], ...(!['local', 'all'].includes(fields.source) && !sources.some(item => item.source_id === fields.source) ? [[fields.source, fields.source]] : []), ...sources.map(item => [item.source_id, `${item.display_name} · ${item.step_count} ${t('requests')}`])].map(([value, label]) => `<option value="${e(value)}" ${fields.source === value ? 'selected' : ''}>${e(label)}</option>`).join('')}</select>`;
}
function facetChipLabel(state, item) {
  const text = item.label_key ? state.discovery?.vocabulary?.terms.find(term => term.key === item.label_key)?.labels[state.language] || item.value : item.value;
  return item.count === null || item.count === undefined ? text : `${text} · ${item.count}`;
}
function facetCard(facet, fields, state, t) {
  const items = facetItems(facet, fields);
  const chosenSet = new Set(facet.field === 'tool' ? (fields.tool ? [fields.tool] : []) : (Array.isArray(fields[facet.field]) ? fields[facet.field] : []));
  return `<div class="facet-card"><div class="facet-card-head"><span>${t(facet.field === 'tool' ? 'tool_name' : facet.field)}</span>${chosenSet.size ? button(t('clear_filter'), 'facet-clear', facet.field, 'class="subtle-btn"') : ''}</div><div class="facet-chips" role="group" aria-label="${t(facet.field === 'tool' ? 'tool_name' : facet.field)}">${items.map(item => `<button type="button" class="facet-chip" data-action="facet-toggle" data-field="${e(facet.field)}" data-value="${e(item.value)}" aria-pressed="${chosenSet.has(item.value)}">${e(facetChipLabel(state, item))}</button>`).join('') || `<span class="facet-meta">${t('empty')}</span>`}</div><small class="facet-meta">${t(facet.complete ? 'facet_complete' : 'facet_incomplete')}${facet.missing_count ? ` · ${t('missing_values')} ${facet.missing_count}` : ''}${facet.not_computed_count ? ` · ${t('not_computed')} ${facet.not_computed_count}` : ''}</small></div>`;
}
function filterPanel(state, t) {
  const fields = state.filters, facets = discoveryFacets(state.discovery), count = activeFilterEntries(fields).length;
  return `<div class="filter-panel">${discoveryStatus(state.discovery?.sources, 'sources', t)}<p class="muted">${t('recorded_day_hint')}</p><div class="source-dates">${discoveryItems(state.discovery, 'dates').map((day, index) => b(`${day.day} · ${day.step_count} ${t('requests')}`, 'scope-day', String(index), `${!day.first_seen || !day.last_seen ? 'disabled' : ''} title="${e(`${day.first_seen || '—'} → ${day.last_seen || '—'}`)}"`)).join('')}${discoveryStatus(state.discovery?.dates, 'dates', t)}</div>
    ${state.authorized && state.contracts.has('ui.filters.get') ? `<p class="muted">${t('facet_counts_note')}</p><div class="facet-grid">${facets.map(facet => facetCard(facet, fields, state, t)).join('')}</div>${discoveryStatus(state.discovery?.facets, 'facets', t)}` : `<div class="facet-grid">${['client', 'protocol', 'provider', 'model', 'kind', 'status', 'tool'].map(key => `<label>${t(key === 'tool' ? 'tool_name' : key)}<input id="${key}" value="${e(Array.isArray(fields[key]) ? fields[key].join(', ') : fields[key] || '')}"></label>`).join('')}</div><p class="muted">${t('filter_comma')}</p>`}
    <div class="facet-extra"><label>${t('star')}<select id="filter-star">${[['', t('all')], ['true', t('starred_only')], ['false', t('unstarred_only')]].map(([value, label]) => `<option value="${value}" ${fields.star === value ? 'selected' : ''}>${label}</option>`).join('')}</select></label>${['session', 'exclude_session', 'client_session_id'].map(key => `<label>${t('filter_' + key)}<input id="filter-${key}" value="${e(fields[key] || '')}"></label>`).join('')}</div><p class="muted">${t('filter_draft_note')}</p><div class="filter-actions">${count ? button(t('clear_all_filters'), 'filters-clear-all', '', 'class="raised"') : ''}<button class="primary" type="submit">${t('apply')}</button></div></div>`;
}
function activeFilterBar(state, t) {
  const entries = activeFilterEntries(state.filters);
  if (!entries.length) return '';
  return `<div class="active-filter-chips">${entries.slice(0, 6).map(({field, value}) => `<button type="button" class="active-chip" data-action="filter-chip-remove" data-field="${e(field)}" data-value="${e(value)}" title="${e(`${field}: ${value}`)}">${e(t(field === 'tool' ? 'tool_name' : field === 'session' || field === 'exclude_session' || field === 'client_session_id' ? 'filter_' + field : field))}: ${e(value)} ×</button>`).join('')}${entries.length > 6 ? `<span class="chip">+${entries.length - 6}</span>` : ''}</div>`;
}
// One row: source, quick time ranges, filters popover with clickable chips, active chips, refresh.
export function renderScope(state, t) {
  const fields = state.filters, preset = state.customRange ? 'custom' : activePreset(state.scope, state.rangePreset), count = activeFilterEntries(fields).length;
  const sourceChanged = state.scope && fields.source !== state.scope.source;
  const applySource = sourceChanged && preset !== 'custom' ? `<button class="primary" type="submit">${t('apply')}</button>` : '';
  return `<form class="scope" id="scope-form">${sourceSelect(state, t)}${applySource}<div class="range-presets" role="group" aria-label="${t('time_range')}">${rangePresets.map(name => button(t('range_' + name), 'scope-preset', name, `class="segment" aria-pressed="${preset === name}"`)).join('')}</div><div class="custom-range" ${preset === 'custom' ? '' : 'hidden'}><input id="since" type="datetime-local" aria-label="${t('since')}" value="${e(fields.since)}"><span aria-hidden="true">–</span><input id="until" type="datetime-local" aria-label="${t('until')}" value="${e(fields.until)}"><button class="raised" type="submit">${t('apply')}</button></div>
    <details class="scope-details" data-filter-details ${state.filterPanelOpen ? 'open' : ''}><summary class="raised">${t('filters')}${count ? ` · ${count}` : ''}</summary>${filterPanel(state, t)}</details>${activeFilterBar(state, t)}<span class="scope-spacer"></span>${b(t('refresh'), 'refresh')}</form>`;
}
export function renderNewRecords(state, t) {
  const value = state.discovery?.counts;
  const follow = b(t('follow_new'), 'follow-new', '', `aria-pressed="${Boolean(state.followNew)}"`);
  if (!value) return follow;
  if (value.status === 'error') return `<div class="coverage" role="status">${e(value.error.code)}${b(t('query_retry'), 'new-count-retry')}</div>`;
  if (!value.new_count && !value.pending_count) return follow;
  return `${follow}<div class="new-records" role="status"><span>${t(value.complete ? 'new_records_exact' : 'new_records_minimum')} ${value.new_count || 0}${value.pending_count ? ` · ${t('pending_records')} ${value.pending_count}` : ''}</span>${b(t('load_new_records'), 'refresh')}</div>`;
}
export const businessLabel = (state, group, value) => termLabel(state.discovery?.vocabulary, group, value, state.language);

export function sourceLabel(state, t) {
  const id = state.scope?.source;
  if (!id) return '—';
  return id === 'local' ? t('local_source') : id === 'all' ? t('all_sources') : discoveryItems(state.discovery, 'sources').find(item => item.source_id === id)?.display_name || id;
}
