// APP-02 / PRO-05 / REC-07: state consistency, not DOM or browser evidence.
import test from 'node:test';
import assert from 'node:assert/strict';
import {initialState, reducer, queryTicket, readerTicket, settingsTicket} from '../../../src/static/v05/core/state.mjs';
import {createStore} from '../../../src/static/v05/core/store.mjs';
import {createReadChannel, mergeFacetPages, updateVocabulary} from '../../../src/static/v05/services/query.mjs';
import {envelope, deferred} from './support.mjs';

const ref = id => ({type: 'step', source_id: 'source-a', id});
const page = (ids = ['step-a'], overrides = {}) => ({itemIds: ids, cacheKey: 'cache-a', snapshotId: 'qs_a', asOf: '2026-09-27T00:00:00Z', coverage: envelope().coverage, next: {page: null, parts: []}, annotationRevision: 4, ...overrides});
test('late A cannot replace B even when transport ignores abort', async () => {
  const channel = createReadChannel();
  const a = deferred(), b = deferred(), received = [];
  const first = channel.begin('A');
  const firstWork = channel.settle(first, () => a.promise, value => received.push(value), assert.fail);
  const second = channel.begin('B');
  const secondWork = channel.settle(second, () => b.promise, value => received.push(value), assert.fail);
  b.resolve('B'); await secondWork; a.resolve('A'); await firstWork;
  assert.equal(first.signal.aborted, true);
  assert.deepEqual(received, ['B']);
  channel.dispose();
});
test('query key and generation both reject stale success and failure without notifying store', () => {
  const store = createStore(reducer, initialState());
  store.dispatch({type: 'query/started', key: 'A'});
  const ticket = queryTicket(store.getState());
  store.dispatch({type: 'query/started', key: 'A'});
  let notifications = 0;
  store.subscribe(() => notifications++);
  const before = store.getState();
  store.dispatch({type: 'query/received', ticket, page: page()});
  store.dispatch({type: 'query/failed', ticket, error: {code: 'internal'}});
  assert.equal(store.getState(), before);
  assert.equal(notifications, 0);
});
test('scope changes clear bulk selection but never rebind the open object', () => {
  let state = reducer(initialState(), {type: 'reader/opened', ref: ref('step-a'), partId: 'response'});
  state = reducer(state, {type: 'selection/bulk', ids: ['step-a', 'step-b']});
  state = reducer(state, {type: 'scope/applied', scope: {source: 'source-b', since: '2026-09-26T00:00:00Z'}});
  assert.equal(state.reader.ref.source_id, 'source-a');
  assert.equal(state.reader.ref.id, 'step-a');
  assert.deepEqual(state.selection.bulkIds, []);
});
test('object and part switches reject old text and clear previous cache keys', () => {
  let state = reducer(initialState(), {type: 'reader/opened', ref: ref('step-a'), partId: 'response', version: 2});
  const old = readerTicket(state);
  state = reducer(state, {type: 'reader/received', ticket: old, cacheKey: 'full-body-in-cache', range: [0, 4], complete: true});
  state = reducer(state, {type: 'reader/opened', ref: ref('step-b'), partId: 'request', version: 3});
  const current = state;
  state = reducer(state, {type: 'reader/received', ticket: old, cacheKey: 'old', range: [4, 8], complete: true});
  assert.equal(state, current);
  assert.deepEqual(state.reader.cacheKeys, []);
  assert.equal(state.reader.status, 'loading');
});
test('new snapshot pages cannot append to old pages; old rows and annotation revision stay fixed', () => {
  let state = reducer(initialState(), {type: 'query/started', key: 'list'});
  const ticket = queryTicket(state);
  state = reducer(state, {type: 'query/received', ticket, page: page()});
  state = reducer(state, {type: 'query/received', ticket, append: true, page: page(['step-b'], {snapshotId: 'qs_b'})});
  assert.equal(state.query.status, 'stale-error');
  assert.deepEqual(state.query.pages[0].itemIds, ['step-a']);
  assert.equal(state.query.queryContext.annotation_revision, 4);
});
test('pending empty pages stay partial, and cancelling refresh does not claim complete', () => {
  let state = reducer(initialState(), {type: 'query/started', key: 'list'});
  state = reducer(state, {type: 'query/received', ticket: queryTicket(state), page: page([], {coverage: {...envelope().coverage, pending: 5, complete: false}})});
  assert.equal(state.query.status, 'partial');
  state = reducer(state, {type: 'query/started', key: 'list', refresh: true});
  state = reducer(state, {type: 'query/cancelled', ticket: queryTicket(state)});
  assert.equal(state.query.status, 'partial');
});
test('new-item count pages replace cumulative counts rather than adding', () => {
  let state = reducer(initialState(), {type: 'query/started', key: 'list'});
  const ticket = queryTicket(state);
  state = reducer(state, {type: 'query/changes', ticket, counts: {new_count: 2, pending_count: 3, complete: false}});
  state = reducer(state, {type: 'query/changes', ticket, counts: {new_count: 5, pending_count: 1, complete: true}});
  assert.equal(state.query.changeNotice.new_count, 5);
});
test('delete preview is immutable and unaffected by source or selection changes', () => {
  const preview = {preview_token: 'frozen-targets', source_id: 'source-a', ids: ['step-a']};
  let state = reducer(initialState(), {type: 'delete/previewed', preview});
  preview.ids.push('step-b');
  state = reducer(state, {type: 'scope/applied', scope: {source: 'source-b'}});
  assert.deepEqual(state.deletion.preview.ids, ['step-a']);
  state = reducer(state, {type: 'delete/expired'});
  state = reducer(state, {type: 'delete/started'});
  assert.equal(state.deletion.status, 'expired');
});
test('settings conflicts retain draft and original baseline for explicit review', () => {
  let state = reducer(initialState(), {type: 'settings/loaded', group: 'recording', value: {enabled: true}, revision: 1});
  state = reducer(state, {type: 'settings/edited', group: 'recording', patch: {enabled: false}});
  state = reducer(state, {type: 'settings/saving', group: 'recording'});
  state = reducer(state, {type: 'settings/conflict', group: 'recording', ticket: settingsTicket(state, 'recording'), current: {revision: 2, enabled: true}});
  assert.equal(state.settings.recording.draft.enabled, false);
  assert.equal(state.settings.recording.baseline.enabled, true);
  assert.equal(state.settings.recording.revision, 1);
});
test('viewing runtime does not acquire recordings; stale revisions and restart identity are handled', () => {
  let state = reducer(initialState(), {type: 'controller/attached', id: 'window-a'});
  const runtime = {boot_id: 'boot-a', runtime_revision: 9, catalog_revision: 4, config_revision: 1, recording_sessions: [{recording_id: 'agent-session', owner_id: 'agent'}]};
  state = reducer(state, {type: 'runtime/received', runtime});
  assert.deepEqual(state.controller.ownedRecordingIds, []);
  state = reducer(state, {type: 'runtime/received', runtime: {...runtime, runtime_revision: 8}});
  assert.equal(state.runtime.runtimeRevision, 9);
  state = reducer(state, {type: 'runtime/received', runtime: {...runtime, boot_id: 'boot-b', runtime_revision: 1}});
  assert.equal(state.controller.id, null);
});
test('facet continuation preserves earlier options and vocabulary unchanged needs its old cache', () => {
  const first = {facets: [{field: 'client', items: [{value: 'a', count: 2, selected: true}], complete: false}]};
  const next = {facets: [{field: 'client', items: [{value: 'b', count: 1, selected: false}], complete: true}]};
  assert.equal(mergeFacetPages(first, next).facets[0].items.length, 2);
  const current = {version: 'v1', terms: [{key: 'a'}]};
  assert.equal(updateVocabulary(current, {version: 'v1', unchanged: true, terms: []}), current);
  assert.throws(() => updateVocabulary(null, {version: 'v1', unchanged: true, terms: []}));
});
test('late setting save cannot overwrite a newer loaded revision, and background reads retain drafts', () => {
  let state = reducer(initialState(), {type: 'settings/loaded', group: 'recording', value: {enabled: true}, revision: 1});
  state = reducer(state, {type: 'settings/edited', group: 'recording', patch: {enabled: false}});
  state = reducer(state, {type: 'settings/loaded', group: 'recording', value: {enabled: true}, revision: 2});
  assert.equal(state.settings.recording.draft.enabled, false);
  const ticket = settingsTicket(state, 'recording');
  state = reducer(state, {type: 'settings/saving', group: 'recording'});
  state = reducer(state, {type: 'settings/loaded', group: 'recording', value: {enabled: true}, revision: 4, discardDraft: true});
  state = reducer(state, {type: 'settings/saved', group: 'recording', ticket, value: {enabled: false}, revision: 3});
  assert.equal(state.settings.recording.revision, 4);
  assert.equal(state.settings.recording.draft.enabled, true);
});
test('job state changes only from service revisions and stale polls cannot reverse terminal results', () => {
  let state = initialState();
  const job = {job_id: 'job-a', revision: 1, updated_at: 1790467200000, state: 'cancelling'};
  state = reducer(state, {type: 'jobs/received', job});
  assert.equal(state.jobs.byId['job-a'].state, 'cancelling');
  state = reducer(state, {type: 'jobs/received', job: {...job, revision: 2, state: 'cancelled'}});
  state = reducer(state, {type: 'jobs/received', job});
  assert.equal(state.jobs.byId['job-a'].state, 'cancelled');
  assert.deepEqual(state.jobs.unreadIds, ['job-a']);
});
