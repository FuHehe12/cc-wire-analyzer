import test from 'node:test';
import assert from 'node:assert/strict';
import {clampSplitFraction, installSplitResize} from '../../../src/static/v05/render/split-resize.mjs';
import {edgePath} from '../../../src/static/v05/render/graph-layout.mjs';
import {renderTimeline} from '../../../src/static/v05/views/timeline.mjs';
import {toggleFacetValue, clearAllFilters, activeFilterEntries, removeFilterEntry} from '../../../src/static/v05/core/filter-chips.mjs';
import {renderContinuous} from '../../../src/static/v05/views/continuous.mjs';
import {inlineId} from '../../../src/static/v05/services/inline-reader.mjs';
import {renderWorkspace} from '../../../src/static/v05/views/workspace.mjs';
import {renderScope} from '../../../src/static/v05/views/discovery.mjs';
import {renderTools} from '../../../src/static/v05/views/tools.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {createCache} from '../../../src/static/v05/services/cache.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {guide, operation, object, envelope} from './support.mjs';

test('split resize clamps ratio and dispatches preview/commit for both vertical and side-by-side modes', () => {
  assert.equal(clampSplitFraction(0.05), 0.2);
  assert.equal(clampSplitFraction(0.95), 0.7);
  assert.equal(clampSplitFraction(Number.NaN), 0.42);
  assert.equal(clampSplitFraction(0.456), 0.46);

  const rootEvents = {}, winEvents = {};
  const previousWindow = globalThis.window;
  globalThis.window = {
    addEventListener: (name, fn) => { winEvents[name] = fn; },
    removeEventListener: (name, fn) => { if (winEvents[name] === fn) delete winEvents[name]; },
  };
  try {
    const previews = [], commits = [];
    let mode = 'vertical';
    const split = {getBoundingClientRect: () => ({left: 100, top: 50, width: 1000, height: 500})};
    const classes = new Set();
    const divider = {
      classList: {add: c => classes.add(c), remove: c => classes.delete(c)},
      closest: sel => (sel === '.split' ? split : sel === '[data-divider="split"]' ? divider : null),
    };
    const root = {
      addEventListener: (name, fn) => { rootEvents[name] = fn; },
      removeEventListener: (name, fn) => { if (rootEvents[name] === fn) delete rootEvents[name]; },
    };
    const dispose = installSplitResize({root, getMode: () => mode, onPreview: r => previews.push(r), onCommit: r => commits.push(r)});
    rootEvents.pointerdown({target: divider, button: 0, preventDefault() {}});
    assert.equal(classes.has('dragging'), true);
    winEvents.pointermove({clientX: 400, clientY: 300});
    winEvents.pointerup();
    assert.equal(classes.has('dragging'), false);
    assert.deepEqual(previews, [0.5]);
    assert.deepEqual(commits, [0.5]);

    mode = 'side';
    rootEvents.pointerdown({target: divider, button: 0, preventDefault() {}});
    winEvents.pointermove({clientX: 450, clientY: 100});
    winEvents.pointerup();
    assert.deepEqual(commits, [0.5, 0.35]);
    dispose();
    assert.equal(rootEvents.pointerdown, undefined);
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('filter chips toggle multi-select values, list active chips, remove one and clear all', () => {
  const base = {source: 'local', since: '2026-12-18T00:00', until: '2026-12-19T00:00', client: [], protocol: [], provider: [], model: [], kind: [], status: [], tool: '', star: '', session: '', exclude_session: '', client_session_id: ''};
  const added = {...base, client: toggleFacetValue(base, 'client', 'claude')};
  assert.deepEqual(added.client, ['claude']);
  const addedTwo = {...added, client: toggleFacetValue(added, 'client', 'opencode'), tool: toggleFacetValue(added, 'tool', 'Read')};
  assert.deepEqual(addedTwo.client, ['claude', 'opencode']);
  assert.equal(addedTwo.tool, 'Read');
  assert.deepEqual(activeFilterEntries(addedTwo), [{field: 'client', value: 'claude'}, {field: 'client', value: 'opencode'}, {field: 'tool', value: 'Read'}]);
  const removed = removeFilterEntry(addedTwo, 'client', 'claude');
  assert.deepEqual(removed.client, ['opencode']);
  assert.equal(removed.tool, 'Read');
  const cleared = clearAllFilters(addedTwo);
  assert.deepEqual(activeFilterEntries(cleared), []);
  assert.equal(cleared.source, 'local');
  assert.equal(cleared.since, base.since);
});

test('continuous reader renders semantic role classes, inline copy button and formatted complete JSON safely', () => {
  const ref = {source_id: 's', type: 'step', id: 'st_1'};
  const parts = [
    {part_id: 'p_user', field: 'content', kind: 'text', direction: 'request', role: 'user', visibility: 'plain', is_new_input: true},
    {part_id: 'p_think', field: 'content', kind: 'reasoning', direction: 'response', role: 'assistant', visibility: 'plain'},
    {part_id: 'p_tool', field: 'arguments', kind: 'tool_use', direction: 'response', role: 'assistant', visibility: 'plain'},
  ];
  const outline = envelope({step: {step_id: 'st_1', source_id: 's'}, parts, pending: false});
  const texts = {p_user: 'hello', p_think: 'thinking', p_tool: '{"path":"<script>x"}'};
  const contracts = createContracts(guide([
    operation('ui.translate', 'POST', '/api/ui/translate', {audience: 'ui', input_schema: object({}, []), output_schema: {type: 'object'}}),
    operation('ui.explain', 'POST', '/api/ui/explain', {audience: 'ui', input_schema: object({}, []), output_schema: {type: 'object'}}),
    operation('ui.snapshots.create', 'POST', '/api/ui/snapshots', {audience: 'ui', input_schema: object({}, []), output_schema: {type: 'object'}}),
  ]));
  for (const language of ['zh', 'en', 'ja']) {
    const html = renderContinuous({
      language, authorized: true, contracts, selected: ref, cache: {get: () => outline},
      readerDisplay: {preview: {json: true}},
      readers: {preview: {ref, outlineKey: 'k', outlineStatus: 'ready', inlineParts: {[inlineId(parts[2])]: {complete: true, readChars: 20, totalChars: 20}}}},
      controllers: {preview: {inlineText: part => texts[part.part_id] || ''}},
    }, 'preview', key => ui(key, language));
    assert.ok(html.includes('block-user'));
    assert.ok(html.includes('block-reasoning'));
    assert.ok(html.includes('block-tool'));
    assert.ok(html.includes('data-action="inline-copy"'));
    assert.ok(html.includes('data-action="inline-model-review"'));
    assert.ok(html.includes('data-value="translate:preview:2"'));
    assert.ok(html.includes('data-value="explain:preview:2"'));
    assert.ok(html.includes('data-action="inline-snapshot-part"'));
    assert.ok(html.includes('&lt;script&gt;'));
    assert.ok(!html.includes('<script>'));
    assert.ok(html.includes('{\n  &quot;path&quot;: &quot;&lt;script&gt;x&quot;\n}'));
  }
});

test('workspace renders split orientation toggle, active filter chips and analysis drawer layout', () => {
  const registry = createContracts(guide([
    operation('ui.filters.get', 'GET', '/api/ui/filters', {params_schema: object({}, []), output_schema: {type: 'object'}}),
  ]));
  const state = {
    contracts: registry, full: false, view: 'requests', splitMode: 'side', language: 'zh', appearance: 'light', scale: 100,
    authorized: true, lines: [{line_id: 'l1', capture_enabled: false}],
    filters: {source: 'local', since: '', until: '', client: ['claude'], model: [], protocol: [], provider: [], kind: [], status: [], tool: '', star: '', session: '', exclude_session: '', client_session_id: ''},
    scope: {source: 'local'}, list: {status: 'ready', pages: [], next: null}, sessions: {status: 'ready', pages: [], next: null},
    readers: {}, cache: createCache(), controllers: {}, runtime: {recording_state: 'stopped', version: '0.5'},
    selected: null, sessionSearch: '', openTurns: [], jobs: [], error: null, notice: null,
    discovery: {facets: {pages: [envelope({facets: [{field: 'client', complete: true, missing_count: 0, not_computed_count: 0, items: [{value: 'claude', count: 3}]}]})]}},
  };
  const wsHtml = renderWorkspace(state);
  assert.ok(wsHtml.includes('split-side'));
  assert.ok(wsHtml.includes('data-divider="split"'));
  assert.ok(wsHtml.includes('data-action="split-orientation"'));
  assert.ok(wsHtml.includes('data-action="quick-start-recording"'));
  const scopeHtml = renderScope(state, key => ui(key, 'zh'));
  assert.ok(scopeHtml.includes('data-action="facet-toggle"'));
  assert.ok(scopeHtml.includes('data-action="filter-chip-remove"'));
  assert.ok(scopeHtml.includes('data-action="filters-clear-all"'));

  const toolsHtml = renderTools({
    analysisDrafts: {tools: {tool: '', group_by: 'none'}},
    analysis: {
      tools: {status: 'ready', pages: [envelope({items: []})]},
      'tool-detail': {status: 'ready', pages: [envelope({call: {name: 'Read', execution: 'client', state: 'paired', reasons: [], pairing_evidence: []}, results: [], result_return_gaps: []})]},
    },
  }, key => ui(key, 'zh'));
  assert.ok(toolsHtml.includes('analysis-layout has-drawer'));
  assert.ok(toolsHtml.includes('class="analysis-drawer"'));
});

test('DAG timeline routes straight same-lane edges, curved cross-lane dispatch edges and renders arrow markers', () => {
  const a = {x: 16, y: 66, width: 236, height: 78};
  const b = {x: 16, y: 168, width: 236, height: 78};
  const c = {x: 288, y: 168, width: 236, height: 78};
  assert.match(edgePath(a, b, {sameLaneDirect: true}), /^M134,144 L134,168$/);
  assert.match(edgePath(a, b, {sameLaneDirect: false}), /^M252,105 C/);
  assert.match(edgePath(a, c), /^M252,/);

  const page = envelope({
    lanes: [
      {lane_id: 'main', identity_state: 'reported', label_ref: 'main-session'},
      {lane_id: 'child', identity_state: 'reported', label_ref: 'subagent-explore'},
    ],
    nodes: [
      {step_id: 'st_1', lane_id: 'main', turn_id: 't1', ingest_seq: 1, kind: 'main', status: 'ok', input_preview: '主任务入口'},
      {step_id: 'st_2', lane_id: 'child', turn_id: 't1', ingest_seq: 2, kind: 'subagent', status: 'ok', input_preview: '子代理读取文件'},
    ],
    edges: [
      {relation_id: 'r1', from_ref: {id: 'st_1'}, to_ref: {id: 'st_2'}, type: 'trigger', state: 'accepted', confidence: 'reported', evidence: []},
    ],
    coverage: {total_steps: 2},
  });
  const html = renderTimeline({language: 'zh', conversation: {data: {session: {source_id: 's'}}}, graph: {status: 'ready', pages: [page], turnId: null}}, key => ui(key, 'zh'));
  assert.ok(html.includes('marker-end="url(#arrow-accepted)"'));
  assert.ok(html.includes('lane-column lane-subagent'));
  assert.ok(html.includes('node-subagent'));
  assert.ok(html.includes('relation  dispatch'));
});
