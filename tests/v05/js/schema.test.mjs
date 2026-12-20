// APP-04 / NFR-08: actual registry-generated schemas plus malformed payloads.
import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {mkdtempSync, rmSync, mkdirSync, writeFileSync} from 'node:fs';
import {compileSchema} from '../../../src/static/v05/services/schema.mjs';
import {createContracts, normalizeParams, operationPath, validateEnvelope} from '../../../src/static/v05/services/contracts.mjs';
import {copyJson} from '../../../src/static/v05/core/json.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {renderAnalysis} from '../../../src/static/v05/views/analysis.mjs';
import {guide, operation, envelope} from './support.mjs';

test('schema adapter accepts actual generated Python contracts, not a copied route table', () => {
  const root = fileURLToPath(new URL('../../../', import.meta.url));
  const isolated = mkdtempSync(join(tmpdir(), 'ccwa-js-schema-'));
  try {
    const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith('CCWA_')));
    Object.assign(env, {PYTHONDONTWRITEBYTECODE: '1', PYTHONIOENCODING: 'utf-8', HOME: isolated, USERPROFILE: isolated, CCWA_V05_HOME: join(isolated, 'v05'), CCWA_HOME: join(isolated, 'old'), CCWA_CLAUDE_SETTINGS: join(isolated, 'client.json')});
    const python = process.env.CCWA_TEST_PYTHON || (process.platform === 'win32' ? join(root, '.venv/Scripts/python.exe') : 'python');
    const run = args => {
      const result = spawnSync(python, ['-B', join(root, 'src/main.py'), ...args], {cwd: root, env, encoding: 'utf8', timeout: 15000, maxBuffer: 4194304});
      assert.equal(result.status, 0, result.stderr || String(result.error));
      return JSON.parse(result.stdout);
    };
    const document = run(['schema']);
    const help = run(['help', 'contracts', '--json']);
    const registry = createContracts(help, {definitions: document.$defs});
    const dimensions = registry.get('stats.get').spec.params_schema.properties.group_by.items.enum;
    assert.ok(dimensions.includes('thread_id'));
    const state = {view: 'stats', contracts: registry, analysisDrafts: {stats: {group_by: ['thread_id']}}};
    for (const language of ['zh', 'en', 'ja']) {
      const page = renderAnalysis(state, key => ui(key, language));
      assert.deepEqual([...page.matchAll(/data-stat-dimension="([^"]+)"/g)].map(m => m[1]), dimensions);
      for (const dimension of dimensions) assert.ok(ui(dimension, language).trim(), language + ': ' + dimension);
    }
    assert.ok(registry.has('runtime.get'));
    assert.ok(registry.has('recording.stop'));
    assert.equal(registry.list().length, document['x-ccwa-operations'].length);
    if (registry.has('steps.list')) assert.equal(registry.get('steps.list').envelopeOutput, true);
    assert.equal(registry.get('runtime.get').envelopeOutput, false);
    for (const definition of Object.values(document.$defs)) compileSchema(definition, {definitions: document.$defs});
    assert.throws(() => registry.get('not_implemented.fake_success'), {code: 'unknown_operation'});
  } finally { rmSync(isolated, {recursive: true, force: true}); }
});
test('unsupported schema rules cannot silently accept data', () => {
  assert.throws(() => compileSchema({type: 'object', dependentRequired: {a: ['b']}}), /Unsupported schema keyword/);
  assert.throws(() => compileSchema({$ref: 'https://example.test/schema'}));
  assert.throws(() => compileSchema({type: 'string', format: 'unknown-format'}));
});
test('finite JSON rejects executable accessors, unsafe numbers, and broken Unicode', () => {
  let called = false;
  assert.throws(() => copyJson({get secret() { called = true; return 'never'; }}));
  assert.equal(called, false);
  const array = [0]; Object.defineProperty(array, '0', {get() { called = true; return 1; }});
  assert.throws(() => copyJson(array)); assert.equal(called, false);
  assert.throws(() => copyJson(new Array(2)));
  assert.throws(() => copyJson({[Symbol('secret')]: 1}));
  assert.throws(() => copyJson({value: Infinity}));
  assert.throws(() => copyJson('\ud800'));
  const object = JSON.parse('{"__proto__":{"polluted":true}}');
  assert.equal(copyJson(object).__proto__.polluted, true);
  assert.equal({}.polluted, undefined);
});
test('schema validates nullable values, references, scalar length, uniqueness and real dates', () => {
  const check = compileSchema({type: 'object', properties: {text: {$ref: '#/$defs/T'}, day: {type: 'string', format: 'date'}, values: {type: 'array', uniqueItems: true, items: {type: 'integer'}}}, required: ['text', 'day'], additionalProperties: false}, {definitions: {T: {type: ['null', 'string'], maxLength: 1}}});
  assert.equal(check({text: '😀', day: '2024-02-29'}).text, '😀');
  assert.equal(check({text: null, day: '2026-09-27'}).text, null);
  assert.throws(() => check({text: 'a', day: '2026-02-29'}));
  assert.throws(() => check({text: 'a', day: '2026-09-27', values: [1, 1]}));
  assert.throws(() => check({text: 'a', day: '2026-09-27', extra: true}));
});
test('operation metadata is immutable and invalid routes/inputs fail before transport', () => {
  const data = guide(); const registry = createContracts(data);
  data.operations[0].path = '/api/changed';
  assert.equal(registry.get('sample.read').spec.path, '/api/samples');
  assert.throws(() => normalizeParams(registry.get('sample.read'), {unknown: 'x'}));
  assert.throws(() => normalizeParams(registry.get('sample.read'), {format: 'html'}));
  assert.throws(() => createContracts(guide([operation('sample.read', 'GET', '//external.test/steal')])));
  const path = createContracts(guide([operation('object.read', 'GET', '/api/objects/{id}')]));
  assert.throws(() => operationPath(path.get('object.read'), {id: '../secret'}));
});
test('missing envelope completeness and invalid domain output fail as contract errors', () => {
  const registry = createContracts(guide());
  assert.equal(validateEnvelope(registry.get('sample.read'), envelope()).data.value, 7);
  assert.throws(() => validateEnvelope(registry.get('sample.read'), envelope({value: '7'})));
  const incomplete = envelope(); delete incomplete.coverage.pending;
  assert.throws(() => validateEnvelope(registry.get('sample.read'), incomplete));
});
test('registered Node glob actually collects nested tests and the gate rejects files outside it', () => {
  const root = fileURLToPath(new URL('../../../', import.meta.url));
  const isolated = mkdtempSync(join(tmpdir(), 'ccwa-node-gate-'));
  try {
    for (const folder of ['unit', 'contract', 'js/nested', 'unregistered']) mkdirSync(join(isolated, 'tests/v05', folder), {recursive: true});
    for (const folder of ['unit', 'contract']) writeFileSync(join(isolated, 'tests/v05', folder, 'test_ok.py'), 'def test_ok(): pass\n');
    writeFileSync(join(isolated, 'tests/v05/js/root.test.mjs'), "import test from 'node:test'; test('root', () => {});\n");
    writeFileSync(join(isolated, 'tests/v05/js/nested/deep.test.mjs'), "import test from 'node:test'; test('nested failure must run', () => { throw new Error('intentional bad sample'); });\n");
    writeFileSync(join(isolated, 'tests/v05/js/support.mjs'), 'export const helper = 1;\n');
    writeFileSync(join(isolated, 'tests/v05/unregistered/extra.test.mjs'), '');
    // A nested test runner must not inherit the parent worker's IPC context.
    const childEnv = {...process.env}; delete childEnv.NODE_TEST_CONTEXT;
    const node = spawnSync(process.execPath, ['--test', 'tests/v05/js/**/*.test.mjs'], {cwd: isolated, env: childEnv, encoding: 'utf8', timeout: 10000});
    assert.equal(node.status, 1, node.stdout + node.stderr); assert.match(node.stdout, /nested failure must run/); assert.match(node.stdout, /tests 2/);
    const python = process.env.CCWA_TEST_PYTHON || (process.platform === 'win32' ? join(root, '.venv/Scripts/python.exe') : 'python');
    const script = "import json,runpy,sys; from pathlib import Path; ns=runpy.run_path(sys.argv[1],run_name='collection_probe'); check=ns['unregistered_v05_tests']; check.__globals__['ROOT']=Path(sys.argv[2]); print(json.dumps(check()))";
    const gate = spawnSync(python, ['-B', '-c', script, join(root, 'tools/checks/verify_all.py'), isolated], {cwd: isolated, encoding: 'utf8', timeout: 10000});
    assert.equal(gate.status, 0, gate.stderr);
    assert.deepEqual(JSON.parse(gate.stdout), ['tests/v05/unregistered/extra.test.mjs']);
  } finally { rmSync(isolated, {recursive: true, force: true}); }
});
