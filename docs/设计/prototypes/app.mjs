import {initialState, reduce, allRecords, visibleRecords} from './state.mjs';
import {translate} from './strings.mjs';
import {currentText} from './fixtures.mjs';
import {review, workspace, guide} from './render.mjs';

let state = initialState();
let toastTimer;
const root = document.documentElement;
const shell = document.querySelector('#workspace');
const dialog = document.querySelector('#guide');
const media = window.matchMedia('(prefers-color-scheme: dark)');
const t = key => translate(state.language, key);
function applyTheme() { root.dataset.theme = state.theme === 'system' ? (media.matches ? 'dark' : 'light') : state.theme; }
function render({keepScroll = true, focus = null} = {}) {
  const oldList = document.querySelector('#list-scroll')?.scrollTop || 0;
  const oldReader = document.querySelector('#reader-scroll')?.scrollTop || 0;
  const active = document.activeElement;
  const activeId = active?.id;
  const activeAction = active?.dataset.action;
  const draftText = document.querySelector('#filter-text')?.value;
  const draftClient = document.querySelector('#filter-client')?.value;
  root.dataset.scheme = state.scheme;
  root.dataset.size = state.size;
  root.lang = {zh: 'zh-CN', en: 'en', ja: 'ja'}[state.language];
  applyTheme();
  document.querySelector('#review').innerHTML = review(state, t);
  shell.innerHTML = workspace(state, t);
  if (keepScroll) {
    if (document.querySelector('#list-scroll')) document.querySelector('#list-scroll').scrollTop = oldList;
    if (document.querySelector('#reader-scroll')) document.querySelector('#reader-scroll').scrollTop = oldReader;
    if (draftText !== undefined) document.querySelector('#filter-text').value = draftText;
    if (draftClient !== undefined) document.querySelector('#filter-client').value = draftClient;
  }
  const nextFocus = focus ? document.querySelector(focus) : activeId ? document.getElementById(activeId) : activeAction ? document.querySelector(`[data-action="${activeAction}"]`) : null;
  nextFocus?.focus({preventScroll: true});
}
function dispatch(action, options) { state = reduce(state, action); render(options); }
function notify(key) {
  const node = document.querySelector('#notification');
  node.textContent = t(key);
  node.classList.add('visible');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.classList.remove('visible'), 3600);
}
function showGuide(evidence = false) { dialog.innerHTML = guide(t, evidence); dialog.showModal(); }
function restore() {
  const scroll = state.returnView?.scroll ?? document.querySelector('#list-scroll')?.scrollTop ?? 0;
  dispatch({type: 'back'}, {focus: `[data-record="${state.selected}"]`});
  const list = document.querySelector('#list-scroll');
  if (list) list.scrollTop = scroll;
}
document.addEventListener('click', async event => {
  const item = event.target.closest('[data-record]');
  if (item) { dispatch({type: 'select', id: item.dataset.record}, {focus: `[data-record="${item.dataset.record}"]`}); return; }
  const control = event.target.closest('[data-action]');
  if (!control) return;
  const action = control.dataset.action;
  if (action.startsWith('scheme-')) return dispatch({type: 'preference', key: 'scheme', value: action.slice(7)});
  if (action.startsWith('part-')) { dispatch({type: 'part', value: action.slice(5)}); document.querySelector('#reader-scroll').scrollTop = 0; return; }
  if (action.startsWith('view-')) return dispatch({type: 'view', value: action.slice(5)}, {keepScroll: false});
  if (action === 'requests') return dispatch({type: 'view', value: 'requests'});
  if (action === 'locate') {
    dispatch({type: 'locate', scroll: document.querySelector('#list-scroll')?.scrollTop || 0});
    document.querySelector('.timeline-node.selected')?.scrollIntoView({block: 'nearest'});
  } else if (action === 'back') restore();
  else if (action === 'session-open') dispatch({type: 'view', value: 'timeline'}, {keepScroll: false});
  else if (action === 'guide') showGuide();
  else if (action === 'evidence') showGuide(true);
  else if (action === 'close-dialog') dialog.close();
  else if (action === 'inactive') notify('inactive');
  else if (action === 'expand') dispatch({type: 'expand'});
  else if (action === 'star') { dispatch({type: 'star'}); notify('starNotice'); }
  else if (action === 'clear') dispatch({type: 'filter', text: '', client: ''}, {keepScroll: false});
  else if (action === 'retry' || action === 'continue') dispatch({type: 'scenario', value: 'ready'});
  else if (action === 'refresh' || action === 'restore') dispatch({type: action}, {keepScroll: false});
  else if (action === 'copy') {
    try {
      const record = allRecords(state).find(r => r.id === state.selected);
      // Real clipboard result, never a simulated success notification.
      const text = ['overview', 'parameters'].includes(state.part) ? document.querySelector('#reader-scroll').innerText : currentText(record, state.part, state.expanded);
      await navigator.clipboard.writeText(text);
      notify('copied');
    } catch { notify('copyFailed'); }
  }
});
document.addEventListener('change', event => {
  if (event.target.dataset.preference) dispatch({type: 'preference', key: event.target.dataset.preference, value: event.target.value});
  if (event.target.id === 'scenario') dispatch({type: 'scenario', value: event.target.value});
  if (event.target.id === 'source') dispatch({type: 'preference', key: 'source', value: event.target.value});
});
document.addEventListener('submit', event => {
  if (event.target.id !== 'filters') return;
  event.preventDefault();
  dispatch({type: 'filter', text: document.querySelector('#filter-text').value.trim(), client: document.querySelector('#filter-client').value}, {keepScroll: false, focus: '#filter-text'});
});
document.addEventListener('keydown', event => {
  if (event.isComposing || dialog.open || /INPUT|SELECT|TEXTAREA/.test(event.target.tagName)) return;
  if (event.key === 'Escape') { event.preventDefault(); restore(); return; }
  const row = event.target.closest('[data-record]');
  if (!row) return;
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault(); dispatch({type: 'select', id: row.dataset.record}); document.querySelector('#reader-scroll')?.focus(); return;
  }
  if (!['ArrowUp', 'ArrowDown'].includes(event.key)) return;
  event.preventDefault();
  const rows = state.view === 'timeline' ? [...allRecords(state)].reverse() : visibleRecords(state, t);
  const index = rows.findIndex(r => r.id === row.dataset.record);
  const next = rows[Math.max(0, Math.min(rows.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1)))];
  dispatch({type: 'select', id: next.id}, {focus: `[data-record="${next.id}"]`});
  document.querySelector(`[data-record="${next.id}"]`)?.scrollIntoView({block: 'nearest'});
});
media.addEventListener('change', applyTheme);
render();
