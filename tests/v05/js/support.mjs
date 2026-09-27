// Pure synthetic transport contracts; domain-schema compatibility is tested
// separately against the actual Python-generated registry in schema.test.mjs.
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';

export const object = (properties, required = Object.keys(properties)) => ({type: 'object', properties, required, additionalProperties: false});
export function operation(id, method = 'GET', path = '/api/samples', extra = {}) {
  return {operation_id: id, method, path, audience: 'shared', formats: ['json'], timeout_ms: 2000, byte_budget: 1024,
    params_schema: object({format: {enum: ['json'], default: 'json'}, tag: {type: 'array', items: {type: 'string'}}, cursor: {type: 'string'}}, []),
    input_schema: method === 'POST' ? object({expected_runtime_revision: {type: 'integer', minimum: 0}}) : null,
    output_schema: object({value: {type: 'integer'}}), idempotency: method === 'POST' ? 'required' : 'none', ...extra};
}
export function guide(operations = [operation('sample.read'), operation('recording.stop', 'POST', '/api/recording/stop')]) {
  return {schema_version: 1, operations, errors: [{code: 'revision_conflict', messages: {zh: '状态已经变化。', en: 'State changed.', ja: '状態が変更されました。'}}], actions: [{kind: 'refresh_state', params: [], labels: {zh: '刷新', en: 'Refresh', ja: '更新'}}]};
}
export const contracts = () => createContracts(guide());
export function envelope(data = {value: 7}) {
  return {data, coverage: {selected: 1, scanned: 1, parsed: 1, partial: 0, unavailable: 0, pending: 0, complete: true, reasons: []}, truncated: false, next: {page: null, parts: []}, as_of: '2026-09-27T00:00:00Z', snapshot_id: 'qs_sample'};
}
export function response(data = envelope(), status = 200) { return new Response(JSON.stringify(data), {status, headers: {'Content-Type': 'application/json'}}); }
export function errorEnvelope(code = 'revision_conflict', action = {kind: 'refresh_state', params: {}}) { return {error: {code, message: 'Specific server explanation', details: {field: 'revision'}, retryable: false, action}, request_id: 'test-request'}; }
export function deferred() { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return {promise, resolve, reject}; }
export const uuid = () => '11111111-1111-4111-8111-111111111111';
export const token = 'test_only_capability_123456789';
