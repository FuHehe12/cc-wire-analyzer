// Headless D1/D2 behavior; these are not rendered page or browser acceptance.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createContracts, validateEnvelope} from '../../../src/static/v05/services/contracts.mjs';
import {createApiClient, createWriteIntent} from '../../../src/static/v05/services/http.mjs';
import {createCache} from '../../../src/static/v05/services/cache.mjs';
import {createDetailsController} from '../../../src/static/v05/services/details.mjs';
import {createFilterState} from '../../../src/static/v05/core/filters.mjs';
import {createWorkspaceNavigation} from '../../../src/static/v05/core/workspace-navigation.mjs';
import {createActionDialog, jobRetryIntent, leaveSettingsDecision} from '../../../src/static/v05/services/dialogs.mjs';
import {operationAvailability, requestRow, jobModel} from '../../../src/static/v05/views/models.mjs';
import {translate, messageKeys, languages} from '../../../src/static/v05/i18n/messages.mjs';
import {operation, guide, object, envelope, response, deferred, token, uuid} from './support.mjs';

const source = '11111111-1111-4111-8111-111111111111';
const ref = id => ({source_id: source, type: 'step', id});
const params = object({source: {type: 'string'}, view: {type: 'string'}, snapshot_id: {type: 'string'}, field: {type: 'string'}, offset_chars: {type: 'integer'}}, []);
function readerRegistry() {
  return createContracts(guide([
    operation('steps.get', 'GET', '/api/steps/{id}', {params_schema: params, output_schema: {type: 'object'}}),
    operation('steps.part', 'GET', '/api/steps/{id}/parts/{part}', {params_schema: params, output_schema: {type: 'object'}}),
  ]));
}
const part = (id = 'st_a') => ({part_id: 'text.1', field: 'text', read_link: `/api/steps/${id}/parts/text.1?field=text&snapshot_id=qs_sample`});
const outline = (id = 'st_a') => envelope({step: {step_id: id, source_id: source}, parts: [part(id)], pending: false});
function textPage(text, offset, last) {
  const page = envelope({part_id: 'text.1', field: 'text', offset_chars: offset, text, total_chars: 3, content_hash: 'a'.repeat(64), is_last: last});
  if (!last) page.next.page = '/api/steps/st_a/parts/text.1?field=text&snapshot_id=qs_sample&offset_chars=2';
  return page;
}
test('registered full-envelope output validates once and rejects a nested envelope', () => {
  const schema = object(Object.fromEntries(Object.keys(envelope()).map(key => [key, key === 'data' ? object({value: {type: 'integer'}}) : true])));
  const registry = createContracts(guide([operation('page.read', 'GET', '/api/page', {output_schema: schema})]));
  assert.equal(registry.get('page.read').envelopeOutput, true);
  assert.equal(validateEnvelope(registry.get('page.read'), envelope()).data.value, 7);
  assert.throws(() => validateEnvelope(registry.get('page.read'), envelope(envelope())));
});
test('a dispatched write aborted by the caller has unknown outcome, not safe cancellation', async () => {
  const registry = createContracts(guide()); const pending = deferred(), abort = new AbortController();
  const api = createApiClient({origin: 'http://localhost:12345', contracts: registry, fetchImpl: () => pending.promise});
  api.setUiToken(token);
  const write = api.write(createWriteIntent(registry, 'recording.stop', {body: {expected_runtime_revision: 1}}, {uuid}), {signal: abort.signal});
  abort.abort(); pending.resolve(response());
  await assert.rejects(write, {code: 'outcome_unknown'}); api.dispose();
});
test('details keeps the fixed object and validates Unicode pages before full copy', async () => {
  const pages = [outline(), textPage('甲😀', 0, false), textPage('乙', 2, true)]; const calls = [];
  const cache = createCache();
  const details = createDetailsController({api: {async read(operationId, options) { calls.push({operationId, options}); return pages.shift(); }}, contracts: readerRegistry(), cache, origin: 'http://localhost:12345'});
  await details.open(ref('st_a')); await details.select('text.1', 'text');
  assert.equal(details.snapshot().readChars, 2); assert.equal(details.loadedText(), '甲😀');
  assert.throws(() => details.loadedText({requireComplete: true}));
  await details.more(); assert.equal(details.loadedText({requireComplete: true}), '甲😀乙');
  assert.equal(calls[0].options.params.source, source);
  assert.equal(calls[2].options.params.offset_chars, 2);
  details.dispose(); cache.clear(); assert.equal(cache.stats().entries, 0);
});
test('opening a step from a list snapshot keeps the snapshot scope instead of sending a different source', async () => {
  const calls = [];
  const details = createDetailsController({api: {async read(operationId, options) { calls.push(options.params); return outline(); }}, contracts: readerRegistry(), cache: createCache(), origin: 'http://localhost:12345'});
  await details.open(ref('st_a'), {snapshotId: 'qs_list'});
  assert.deepEqual(calls[0], {view: 'outline', snapshot_id: 'qs_list'});
  assert.equal(details.snapshot().outlineStatus, 'ready'); details.dispose();
});
test('late object A cannot overwrite B and part hash changes are explicit errors', async () => {
  const pending = deferred(); let calls = 0;
  const details = createDetailsController({api: {read() { return ++calls === 1 ? pending.promise : Promise.resolve(outline('st_b')); }}, contracts: readerRegistry(), cache: createCache(), origin: 'http://localhost:12345'});
  const a = details.open(ref('st_a')); await details.open(ref('st_b')); pending.resolve(outline()); await a;
  assert.equal(details.snapshot().ref.id, 'st_b'); details.dispose();
  const bad = textPage('乙', 2, true); bad.data.content_hash = 'b'.repeat(64);
  const pages = [outline(), textPage('甲😀', 0, false), bad];
  const changed = createDetailsController({api: {async read() { return pages.shift(); }}, contracts: readerRegistry(), cache: createCache(), origin: 'http://localhost:12345'});
  await changed.open(ref('st_a')); await changed.select('text.1', 'text'); await changed.more();
  assert.equal(changed.snapshot().error.code, 'contract_invalid');
  assert.equal(changed.loadedText(), '甲😀'); assert.throws(() => changed.loadedText({requireComplete: true})); changed.dispose();
});
test('filter drafts apply atomically, reject unknown fields and ignore stale candidates', () => {
  const registry = createContracts(guide([operation('steps.list', 'GET', '/api/steps', {params_schema: object({model: {type: 'array', items: {type: 'string'}}, star: {type: 'boolean'}}, [])})]));
  const filters = createFilterState({contracts: registry}); const ticket = filters.facetTicket();
  filters.edit({model: ['one']}); assert.deepEqual(filters.snapshot().applied, {});
  filters.apply(); assert.equal(filters.receiveFacets(ticket, {facets: []}), false);
  filters.edit({search_secret: 'unregistered'}); assert.throws(() => filters.apply());
  assert.deepEqual(filters.snapshot().applied, {model: ['one']});
  filters.reset(); filters.remove('model'); filters.edit({star: false}); assert.deepEqual(filters.apply().scope, {star: false});
});
test('timeline temporary navigation restores exact filters, anchor, focus and history', () => {
  const navigation = createWorkspaceNavigation();
  const original = {route: {path: '/recording/requests', params: {source}}, scope: {model: ['m'], since: 'yesterday'}, search: 'private query', anchor: {id: 'st_a', offset: 71}, focus: {id: 'row-a'}, selectedRef: ref('st_a'), timeline: {zoom: 150, lanes: ['x']}};
  navigation.savePosition(original);
  navigation.locateTimeline({sessionRef: {...ref('se_1'), type: 'session'}, stepRef: ref('st_b'), occurrenceId: 'oc_1'});
  navigation.locateTimeline({sessionRef: {...ref('se_1'), type: 'session'}, stepRef: ref('st_c')});
  assert.equal(navigation.snapshot().current.route.path, '/recording/timeline');
  assert.deepEqual(navigation.returnToOrigin(), original);
  navigation.navigate({...original, route: {path: '/settings/display', params: {}}});
  assert.deepEqual(navigation.back(), original); assert.equal(navigation.forward().route.path, '/settings/display'); navigation.dispose();
});
test('dialog duplicate submits share an intent; hiding does not cancel; conflict needs fresh review', async () => {
  const registry = createContracts(guide()); const pending = deferred(); const intents = [];
  const dialog = createActionDialog({contracts: registry, uuid, api: {write(intent) { intents.push(intent); return pending.promise; }}});
  dialog.prepare('recording.stop', {body: {expected_runtime_revision: 5}}, {count: 2});
  const first = dialog.submit(); assert.equal(dialog.submit(), first); dialog.hide();
  pending.reject(Object.assign(new Error('conflict'), {code: 'revision_conflict'}));
  await assert.rejects(first); assert.equal(dialog.snapshot().phase, 'conflict'); assert.equal(intents.length, 1);
  await assert.rejects(dialog.submit()); assert.equal(intents[0].body.expected_runtime_revision, 5);
  dialog.discard(); assert.equal(dialog.snapshot().phase, 'closed');
});
test('uncertain action retries same key; job retry checks reviewed version and inputs', async () => {
  const registry = createContracts(guide()); const seen = [];
  const dialog = createActionDialog({contracts: registry, uuid, api: {async write(intent) { seen.push(intent); if (seen.length === 1) throw Object.assign(new Error(), {code: 'outcome_unknown'}); return envelope(); }}});
  dialog.prepare('recording.stop', {body: {expected_runtime_revision: 4}}); await assert.rejects(dialog.submit());
  assert.throws(() => dialog.discard()); await dialog.submit(); assert.equal(seen[0], seen[1]);
  const jobs = createContracts(guide([operation('ui.jobs.retry', 'POST', '/api/ui/jobs/{id}/retry', {input_schema: object({expected_revision: {type: 'integer'}})})]));
  const job = {job_id: uuid(), state: 'interrupted', revision: 2, input_digest: 'a'.repeat(64), input_revision: 3, settings_revision: 8};
  assert.equal(jobRetryIntent(jobs, job, job, {uuid}).body.expected_revision, 2);
  assert.throws(() => jobRetryIntent(jobs, job, {...job, settings_revision: 7}, {uuid}));
  assert.equal(leaveSettingsDecision({a: {dirtyKeys: ['theme'], saving: false}}).canLeave, false);
});
test('view models distinguish unknown from zero and only expose registered capabilities', () => {
  const registry = createContracts(guide());
  assert.deepEqual(operationAvailability(registry, 'ui.not_implemented'), {enabled: false, reasonKey: 'unavailable'});
  assert.equal(operationAvailability(registry, 'recording.stop').reasonKey, 'desktop');
  const row = requestRow({source_id: source, step_id: 'st_a', ingest_seq: 4, started_at: 'now', client: null, model: null, status: 'upstream_error', capture_state: 'complete', parse_state: 'complete', usage: {input: null, output: 0}, changes: {parameters: {state: 'unknown', changed_names: [], compared_step_id: null}}, annotation: {star: false, revision: 0}, membership: 'unknown', session_id: null, turn_id: null, actor_id: null, preview: null});
  assert.equal(row.usage.output.text, '0'); assert.equal(row.usage.input.text, '未录得'); assert.equal(row.status.label, '上游错误');
  const job = jobModel({job_id: uuid(), state: 'running', phase: 'read', total_units: null, completed_units: 9, unit: 'items', cancellable: true, result_ref: null, object_ref: null, error: null}, registry);
  assert.equal(job.progress.ratio, null); assert.equal(job.cancel.enabled, false);
  for (const language of languages) for (const key of messageKeys) assert.ok(translate(key, language, {names: '<unsafe>', count: 0}).length);
});
