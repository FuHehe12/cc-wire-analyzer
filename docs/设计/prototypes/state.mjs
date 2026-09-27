// Pure presentation state. No network, persistence or product capability implied.
import {records, extraRecords} from './fixtures.mjs';
export function initialState() {
  return {scheme: 'a', theme: 'light', size: 'normal', language: 'zh', scenario: 'ready', source: 'local', selectedSource: 'local', view: 'requests', selected: 'r12', part: 'response', opened: false, expanded: false, filter: '', client: '', stars: [], added: false, returnView: null, scroll: 0};
}
export function allRecords(state) { return state.added ? [...extraRecords, ...records] : records; }
export function visibleRecords(state, t) {
  if (state.scenario === 'empty' || state.scenario === 'loading') return [];
  return allRecords(state).filter(r => (!state.client || r.client === state.client) &&
    (!state.filter || `${t(r.title)} ${r.model} ${r.client} Read ${r.id}`.toLowerCase().includes(state.filter.toLowerCase())));
}
export function reduce(state, action) {
  switch (action.type) {
    case 'preference': return {...state, [action.key]: action.value};
    case 'scenario': return {...state, scenario: action.value, selected: action.value === 'partial' ? 'r04' : state.selected};
    case 'filter': return {...state, filter: action.text, client: action.client, scenario: 'ready', scroll: 0};
    case 'select': return {...state, selected: action.id, selectedSource: state.source, opened: true, expanded: false};
    case 'part': return {...state, part: action.value, expanded: false};
    case 'star': return {...state, stars: state.stars.includes(state.selected) ? state.stars.filter(id => id !== state.selected) : [...state.stars, state.selected]};
    case 'expand': return {...state, expanded: !state.expanded};
    case 'view': return {...state, view: action.value, returnView: null, opened: false};
    case 'locate': return {...state, view: 'timeline', returnView: state.returnView || {view: state.view, source: state.source, filter: state.filter, client: state.client, scroll: action.scroll}, opened: false};
    case 'back': return state.returnView ? {...state, ...state.returnView, returnView: null, opened: false} : {...state, view: 'requests', opened: false};
    case 'refresh': return {...state, scenario: 'ready', added: true, scroll: 0};
    case 'restore': return {...state, scenario: 'ready', filter: '', client: '', added: false, scroll: 0};
    default: throw new Error(`Unknown D0 action: ${action.type}`);
  }
}
