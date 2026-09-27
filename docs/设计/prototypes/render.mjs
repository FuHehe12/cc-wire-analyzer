import {allRecords, visibleRecords} from './state.mjs';
import {parts, currentText, sampleRequest, sampleResponse} from './fixtures.mjs';

export function esc(value) { return String(value).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c])); }
const paths = {
  pulse: 'M2 12h4l3-8 5 16 3-8h5', list: 'M8 5h13M8 12h13M8 19h13M2 5h1M2 12h1M2 19h1',
  folder: 'M3 6h7l2 3h9v11H3zM3 6V4h7l2 2', book: 'M3 4h7l2 2 2-2h7v15h-7l-2 2-2-2H3zM12 6v15',
  diagnosis: 'M4 12h4l3-6 3 12 3-6h3M3 3h18v18H3z', gear: 'M9 3h6l1 4 4 2v6l-4 2-1 4H9l-1-4-4-2V9l4-2zM9 12a3 3 0 1 0 6 0a3 3 0 1 0-6 0',
  connect: 'M8 3v5m8-5v5M6 8h12v4a6 6 0 0 1-12 0zM12 18v4', arrow: 'M14 6l-6 6 6 6M8 12h13',
  search: 'M15 15l6 6M17 10a7 7 0 1 0-14 0a7 7 0 1 0 14 0', refresh: 'M20 10a8 8 0 1 0-2 8M20 4v6h-6',
  branch: 'M6 3v18M6 8h8a4 4 0 0 0 4-4V3M3 3h6M3 21h6M15 3h6', copy: 'M8 8h13v13H8zM16 8V3H3v13h5',
  star: 'M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z', check: 'M4 12l5 5L20 6',
  clock: 'M12 7v5l4 2M21 12a9 9 0 1 0-18 0a9 9 0 1 0 18 0', close: 'M5 5l14 14M5 19L19 5',
  info: 'M12 11v6M12 7v1M21 12a9 9 0 1 0-18 0a9 9 0 1 0 18 0', warning: 'M12 3l10 18H2zM12 9v5M12 17v1',
  chevron: 'M8 5l7 7-7 7', code: 'M8 5l-6 7 6 7M16 5l6 7-6 7M14 2l-4 20', grid: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
};
export function icon(name) { return `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name] || paths.list}"/></svg>`; }
function button(action, label, iconName, extra = '') { return `<button type="button" data-action="${action}" aria-label="${esc(label)}" ${extra}>${iconName ? icon(iconName) : ''}<span>${esc(label)}</span></button>`; }
function option(value, label, current) { return `<option value="${esc(value)}" ${value === current ? 'selected' : ''}>${esc(label)}</option>`; }
export function review(state, t) {
  const select = (id, label, values) => `<label class="review-control" for="${id}"><span>${t(label)}</span><select id="${id}" data-preference="${id}">${values.map(([value, text]) => option(value, text, state[id])).join('')}</select></label>`;
  return `<div class="review-title"><span class="preview-seal">D0</span><div><strong>${t('prototype')}</strong><small>${t('synthetic')}</small></div></div>
    <div class="candidate-switch" role="group" aria-label="${t('prototype')}">${['a', 'b'].map(value => button(`scheme-${value}`, t(value === 'a' ? 'candidateA' : 'candidateB'), null, `aria-pressed="${state.scheme === value}"`)).join('')}</div>
    <div class="review-options">${select('language', 'language', [['zh', '中文'], ['en', 'English'], ['ja', '日本語']])}${select('theme', 'theme', ['light', 'dark', 'system'].map(v => [v, t(v)]))}${select('size', 'size', ['normal', 'large'].map(v => [v, t(v)]))}
    <label class="review-control" for="scenario"><span>${t('demo')}</span><select id="scenario">${['ready', 'loading', 'empty', 'error', 'partial'].map(v => option(v, t(v), state.scenario)).join('')}</select></label>${button('guide', t('guide'), 'info', 'class="guide-button"')}</div>`;
}
function navigation(t) {
  return `<nav class="global-nav" aria-label="${t('workspace')}">${[['capture', 'pulse'], ['prompts', 'book'], ['diagnostics', 'diagnosis'], ['data', 'folder'], ['settings', 'gear']].map(([key, symbol], i) => button(i ? 'inactive' : 'requests', t(key), symbol, i ? `title="${t('inactive')}" aria-disabled="true"` : 'aria-current="page"')).join('')}</nav>`;
}
function scope(state, t) {
  return `<div class="scope-bar"><div class="scope-origin"><label class="source-select">${icon('folder')}<span class="sr-only">${t('source')}</span><select id="source">${option('local', t('local'), state.source)}${option('imported', t('imported'), state.source)}</select></label><span class="scope-divider"></span><span class="date">2026 / 09 / 27</span><span class="zone" title="${t('timezone')}">UTC+08:00</span></div>
    <form id="filters" class="filters"><label class="search-field">${icon('search')}<span class="sr-only">${t('filter')}</span><input id="filter-text" type="search" placeholder="${t('filter')}" value="${esc(state.filter)}" autocomplete="off"></label>
    <label><span class="sr-only">${t('client')}</span><select id="filter-client">${option('', t('allClients'), state.client)}${option('Claude Code', 'Claude Code', state.client)}${option('OpenCode', 'OpenCode', state.client)}</select></label><button class="apply" type="submit">${t('apply')}</button>${state.filter || state.client ? button('clear', t('clear'), 'close') : ''}</form></div>`;
}
function status(record, t) {
  return `<span class="request-status ${record.status}">${icon(record.status === 'complete' ? 'check' : 'warning')}<span>${t(record.status)}</span>${record.status === 'failed' ? '<b>529</b>' : ''}</span>`;
}
function stateMessage(state, t) {
  const key = state.scenario === 'loading' ? 'loading' : 'empty';
  return `<div class="empty-state"><div class="state-symbol ${key}">${icon(key === 'loading' ? 'refresh' : 'folder')}</div><h2>${t(key + 'Title')}</h2><p>${t(key + 'Body')}</p>${button(key === 'loading' ? 'continue' : 'restore', t(key === 'loading' ? 'continue' : 'restoreSamples'), 'refresh', 'class="primary"')}</div>`;
}
function table(state, t) {
  const rows = visibleRecords(state, t);
  if (!rows.length) return stateMessage(state, t);
  return `<div class="table-scroll" id="list-scroll"><table class="request-table" role="grid" aria-label="${t('requests')}"><thead><tr>${['ingest', 'time', 'client', 'summary', 'model', 'status', 'duration', 'usage'].map(k => `<th scope="col">${t(k)}</th>`).join('')}</tr></thead><tbody>${rows.map(r => `<tr data-record="${r.id}" tabindex="0" aria-selected="${state.selected === r.id}" class="${state.selected === r.id ? 'selected' : ''}"><td class="ingest">${r.ingest}</td><td class="mono time">${r.time}</td><td><span class="client-mark ${r.client === 'OpenCode' ? 'oc' : 'cc'}"></span>${r.client}</td><td class="summary-cell"><span class="row-title">${esc(t(r.title))}</span>${r.changed ? `<span class="change-mark" title="${t('parameterChange')}">Δ</span>` : ''}${state.stars.includes(r.id) ? `<span class="row-star">${icon('star')}</span>` : ''}</td><td class="model-cell">${r.model}</td><td>${status(r, t)}</td><td class="mono">${r.duration}</td><td class="mono usage">${r.input}<span> / ${r.output}</span></td></tr>`).join('')}</tbody></table></div>`;
}
function timeline(state, t) {
  const rows = [...allRecords(state)].reverse();
  return `<div class="timeline-scroll" id="list-scroll"><div class="timeline-head"><div><strong>${t('sessionTitle')}</strong><span>${t('sessionHint')}</span></div><small>${t('orderNote')}</small></div><div class="lanes"><div class="lane-title">${icon('pulse')}<strong>${t('mainLane')}</strong><span>Claude Code</span></div><div class="lane-title">${icon('branch')}<strong>${t('childLane')}</strong><span>OpenCode</span></div>${rows.map((r, i) => `<div class="timeline-row"><span class="sequence">${String(i + 1).padStart(2, '0')}</span>${r.lane === 'child' ? '<span class="lane-empty"></span>' : ''}<button data-record="${r.id}" class="timeline-node ${state.selected === r.id ? 'selected' : ''}" aria-pressed="${state.selected === r.id}"><span class="node-time">${r.time}</span><strong>${t(r.title)}</strong>${status(r, t)}</button>${r.lane === 'main' ? '<span class="lane-empty"></span>' : ''}</div>${r.id === 'r05' ? `<div class="relation">${button('evidence', `${t('explicit')} · parent_session_id`, 'branch', `title="${t('evidence')}"`)}</div>` : ''}`).join('')}</div></div>`;
}
function sessionList(state, t) {
  return `<div class="session-browser"><button class="session-row" data-action="session-open"><span class="session-emblem">${icon('branch')}</span><span><strong>${t('sessionTitle')}</strong><small>sample-main · Claude Code / OpenCode</small></span><span class="session-meta">12 ${t('records')}<small>14:31:12 – 14:32:18</small></span>${icon('chevron')}</button><p>${t('sessionHint')}</p></div>`;
}
function readerBody(record, state, t) {
  if (state.part === 'parameters') return `<div class="document-heading"><h2>${t('parameters')}</h2><span class="document-badge">${record.changed ? t('parameterChange') : t('unchanged')}</span></div><table class="parameter-table"><thead><tr><th>${t('field')}</th><th>${t('value')}</th><th>${t('meaning')}</th></tr></thead><tbody>${[['model', record.model, t('model')], ['max_tokens', '8192', t('limitMeaning')], ['stream', 'true', t('streamMeaning')], ['temperature', '1', t('temperatureMeaning')]].map(row => `<tr>${row.map(v => `<td>${esc(v)}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
  if (state.part === 'overview') return `<div class="document-heading"><h2>${t('overview')}</h2>${status(record, t)}</div><dl class="facts"><div><dt>${t('client')}</dt><dd>${record.client}</dd></div><div><dt>${t('model')}</dt><dd>${record.model}</dd></div><div><dt>${t('duration')}</dt><dd>${record.duration}</dd></div><div><dt>${t('usage')}</dt><dd>${record.input} / ${record.output}</dd></div></dl><h3>${t('request')}</h3><p class="prose">${esc(sampleRequest)}</p><h3>${t('response')}</h3><p class="prose">${esc(sampleResponse.split('\n\n')[0])}</p>`;
  const text = currentText(record, state.part, state.expanded);
  return `<div class="document-heading"><h2>${t(state.part)}</h2><span class="document-badge">${state.part === 'raw' ? t('rawLabel') : t('parsed')}</span></div>${state.part === 'tools' ? `<div class="evidence-note">${icon('branch')}<strong>${t('pairEvidence')}</strong><span>${t('interval')} 1.42 s</span></div>` : ''}<pre class="body-text ${['raw', 'tools'].includes(state.part) ? 'code-text' : 'prose'}">${esc(text)}</pre>${state.part === 'request' ? button('expand', t(state.expanded ? 'less' : 'more') + (state.expanded ? '' : ` · ${t('hidden')}`), 'chevron', 'class="expand-content"') : ''}${state.part === 'tools' ? `<p class="reader-footnote">${t('notExecution')}</p>` : ''}<div class="body-end"><span></span><small>${t('synthetic')}</small><span></span></div>`;
}
function detail(state, t) {
  const record = allRecords(state).find(r => r.id === state.selected) || allRecords(state)[0];
  return `<section class="detail" aria-label="${t('parts')}"><header class="detail-header"><div class="detail-identity">${button('back', t('back'), 'arrow', 'class="back-button"')}<span class="object-index">#${record.ingest}</span><strong>${t(record.title)}</strong><span class="detail-source">${t(state.selectedSource)}</span></div><div class="detail-actions">${button('star', t(state.stars.includes(record.id) ? 'unstar' : 'star'), 'star', `class="icon-action ${state.stars.includes(record.id) ? 'active' : ''}" aria-pressed="${state.stars.includes(record.id)}"`)}${button('locate', t('locate'), 'branch')}${button('copy', t('copy'), 'copy', 'class="copy-action"')}</div></header>
    ${state.source !== state.selectedSource || ((state.filter || state.client) && !visibleRecords(state, t).some(r => r.id === record.id)) ? `<div class="location-banner" role="status">${icon('info')}<span>${t('outsideScope')}</span></div>` : ''}
    ${record.status === 'gap' || state.scenario === 'partial' ? `<div class="partial-warning" role="status">${icon('warning')}<strong>${t('gap')}</strong><span>${t('partialBody')}</span></div>` : ''}
    <div class="reader"><nav class="part-tree" aria-label="${t('parts')}"><div class="tree-label">${t('parts')}</div>${parts.map((p, i) => button(`part-${p}`, t(p), ['grid', 'gear', 'book', 'arrow', 'list', 'branch', 'code'][i], `aria-current="${state.part === p ? 'true' : 'false'}"`)).join('')}<div class="tree-origin"><span>${record.client}</span><code>${record.id} / sample</code><span>${record.time}</span></div></nav><div class="document-well"><article id="reader-scroll" class="document" tabindex="0">${readerBody(record, state, t)}</article></div></div></section>`;
}
export function workspace(state, t) {
  const count = visibleRecords(state, t).length;
  return `<div class="brand"><div class="brand-symbol">${icon('pulse')}</div><div class="brand-title"><strong>CC Wire Analyzer</strong><small>0.5 / ${t('workspace')}</small></div></div>${navigation(t)}
    <header class="app-header"><div class="workspace-name"><strong>${state.scheme === 'a' ? 'CC Wire Analyzer' : t('workspace')}</strong><span>${state.scheme === 'a' ? t('candidateA') : t('candidateB')}</span></div><div class="runtime"><span class="offline-dot"></span>${t('disconnected')}${button('inactive', t('connect'), 'connect', `aria-disabled="true" title="${t('synthetic')}"`)}</div></header>
    <div class="workspace-content">${scope(state, t)}<div class="view-bar"><div class="view-tabs" role="group" aria-label="${t('workspace')}">${[['requests', 'list'], ['sessions', 'folder'], ['timeline', 'branch']].map(([key, symbol]) => button(`view-${key}`, t(key), symbol, `aria-pressed="${state.view === key}"`)).join('')}</div><div class="list-meta"><span>${count} ${t('records')}</span><span class="sort-order">${state.view === 'requests' ? t('newest') : t('orderNote')}</span>${state.added ? '' : button('refresh', t('newRecords'), 'refresh', 'class="new-records"')}${button('restore', t('refresh'), 'refresh', 'class="icon-only"')}</div></div>
    ${state.returnView ? `<div class="location-banner">${icon('branch')}<span>${t('located')}</span>${button('back', t('restore'), 'arrow')}</div>` : ''}
    ${state.scenario === 'error' ? `<div class="error-banner" role="alert">${icon('warning')}<div><strong>${t('errorTitle')}</strong><span>${t('errorBody')}</span></div>${button('retry', t('retry'), 'refresh')}</div>` : ''}
    <div class="split-area ${state.opened ? 'detail-open' : ''}"><section class="record-region" aria-label="${t(state.view)}">${state.scenario === 'empty' || state.scenario === 'loading' ? stateMessage(state, t) : state.view === 'timeline' ? timeline(state, t) : state.view === 'sessions' ? sessionList(state, t) : table(state, t)}</section><div class="split-divider" aria-hidden="true"><span></span></div>${detail(state, t)}</div>
    <footer class="status-bar"><span>${icon('info')}${t('synthetic')}</span><span class="keyboard-hint">${t('shortcuts')}</span><span>${t('page')}</span></footer></div>`;
}
export function guide(t, evidence = false) {
  return `<div class="dialog-heading"><h2>${t(evidence ? 'evidence' : 'guideTitle')}</h2>${button('close-dialog', t('close'), 'close')}</div>${evidence ? `<p>${t('evidenceText')}</p>` : `<div class="design-description"><h3>${t('candidateA')}</h3><p>${t('candidateAText')}</p><h3>${t('candidateB')}</h3><p>${t('candidateBText')}</p></div><p>${t('guideBody')}</p>`}`;
}
