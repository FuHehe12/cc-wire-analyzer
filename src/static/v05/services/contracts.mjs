// feature_ids: APP-02, APP-04, NFR-07, NFR-08
// The service registry is the only operation/path/schema catalog.
import {copyJson, freezeJson} from '../core/json.mjs';
import {compileSchema, ContractError} from './schema.mjs';

export function createContracts(guide, {definitions = {}} = {}) {
  const data = freezeJson(guide);
  if (data.schema_version !== 1 || !Array.isArray(data.operations) || !Array.isArray(data.errors) || !Array.isArray(data.actions)) throw new ContractError('Unsupported guide document');
  const localized = value => value && ['zh', 'en', 'ja'].every(language => typeof value[language] === 'string');
  if (data.errors.some(item => typeof item.code !== 'string' || !localized(item.messages)) || new Set(data.errors.map(item => item.code)).size !== data.errors.length) throw new ContractError('Invalid local error catalog');
  if (data.actions.some(item => typeof item.kind !== 'string' || !Array.isArray(item.params) || !item.params.every(key => typeof key === 'string') || !localized(item.labels)) || new Set(data.actions.map(item => item.kind)).size !== data.actions.length) throw new ContractError('Invalid recovery catalog');
  const operations = new Map();
  const routes = new Set();
  for (const item of data.operations) {
    if (!/^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$/.test(item.operation_id) || !['GET', 'POST'].includes(item.method)) throw new ContractError('Invalid operation identifier or method');
    if (typeof item.path !== 'string' || !/^\/api\/[A-Za-z0-9_/{.}-]+$/.test(item.path) || item.path.includes('..') || item.path.includes('//')) throw new ContractError('Unsafe operation path');
    if (!['shared', 'ui'].includes(item.audience) || !Array.isArray(item.formats) || !item.formats.includes('json')) throw new ContractError('Unsupported operation transport');
    if (!Number.isSafeInteger(item.timeout_ms) || item.timeout_ms < 1 || item.timeout_ms > 120000 || !Number.isSafeInteger(item.byte_budget) || item.byte_budget < 1 || item.byte_budget > 1048576) throw new ContractError('Invalid operation budget');
    if (operations.has(item.operation_id) || routes.has(`${item.method} ${item.path}`)) throw new ContractError('Duplicate operation or route');
    if (item.params_schema?.type !== 'object' || item.params_schema.additionalProperties !== false) throw new ContractError('Parameters must reject unknown fields');
    if (item.method === 'POST' && (!item.input_schema || item.idempotency !== 'required')) throw new ContractError('Writes require input schema and idempotency');
    if (item.request_media_type !== undefined && item.request_media_type !== null && !['application/json','application/octet-stream'].includes(item.request_media_type)) throw new ContractError('Unsupported request media type');
    for(const [field,header] of Object.entries(item.input_headers||{})) if(!Object.hasOwn(item.input_schema?.properties||{},field)||typeof header!=='string'||!/^[A-Za-z][A-Za-z0-9-]*$/.test(header)||/^(authorization|cookie|origin|host|content-type|content-length|idempotency-key|x-ccwa-ui-token|sec-.*)$/i.test(header))throw new ContractError('Unsafe upload header mapping');
    const headerNames=Object.values(item.input_headers||{}).map(name=>name.toLowerCase());if(new Set(headerNames).size!==headerNames.length)throw new ContractError('Duplicate upload header mapping');
    const params = compileSchema(item.params_schema, {definitions});
    const result = compileSchema(item.output_schema, {definitions});
    const input = item.input_schema ? compileSchema(item.input_schema, {definitions}) : null;
    routes.add(`${item.method} ${item.path}`);
    const envelopeOutput = ['data', 'coverage', 'truncated', 'next', 'as_of', 'snapshot_id'].every(key => item.output_schema.required?.includes(key) && Object.hasOwn(item.output_schema.properties || {}, key));
    operations.set(item.operation_id, Object.freeze({spec: item, params, result, input, envelopeOutput}));
  }
  return Object.freeze({
    guide: data,
    has: id => operations.has(id),
    get(id) {
      const operation = operations.get(id);
      if (!operation) { const error = new Error('This operation is not registered by this service'); error.code = 'unknown_operation'; throw error; }
      return operation;
    },
    list: () => [...operations.keys()],
  });
}
export function normalizeParams(operation, values = {}) {
  const params = copyJson(values);
  if (!params || Array.isArray(params) || typeof params !== 'object') throw new ContractError('Query parameters must be an object');
  for (const [key, schema] of Object.entries(operation.spec.params_schema.properties || {})) {
    if (!Object.hasOwn(params, key) && Object.hasOwn(schema, 'default')) params[key] = copyJson(schema.default);
  }
  if (params.format !== undefined && params.format !== 'json') throw new ContractError('JSON client cannot request a rendered view');
  return operation.params(params);
}
export function queryString(params) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    for (const item of Array.isArray(value) ? value : [value]) {
      if (!['string', 'number', 'boolean'].includes(typeof item)) throw new ContractError('Query values must be scalar');
      query.append(key, String(item));
    }
  }
  return query.toString();
}
export function operationPath(operation, values = {}) {
  const fields = [...operation.spec.path.matchAll(/\{([a-z_]+)\}/g)].map(match => match[1]);
  if (Object.keys(values).length !== fields.length || !fields.every(key => Object.hasOwn(values, key))) throw new ContractError('Path parameters differ from the registered route');
  return operation.spec.path.replace(/\{([a-z_]+)\}/g, (_, key) => {
    const value = values[key];
    if (typeof value !== 'string' || !value || value.length > 512 || /[\x00-\x20/\\?#]/.test(value) || ['.', '..'].includes(value)) throw new ContractError('Invalid path identifier');
    return encodeURIComponent(value);
  });
}
const count = {type: 'integer', minimum: 0};
const envelopeCheck = compileSchema({type: 'object', required: ['data', 'coverage', 'truncated', 'next', 'as_of', 'snapshot_id'], additionalProperties: false,
  properties: {data: true, coverage: {type: 'object', required: ['selected', 'scanned', 'parsed', 'partial', 'unavailable', 'pending', 'complete', 'reasons'], additionalProperties: false,
    properties: {selected: {anyOf: [count, {type: 'null'}]}, scanned: count, parsed: count, partial: count, unavailable: count, pending: count, complete: {type: 'boolean'}, reasons: {type: 'array'}}},
    truncated: {type: 'boolean'}, next: {type: 'object', required: ['page', 'parts'], additionalProperties: false, properties: {page: {type: ['string', 'null']}, parts: {type: 'array'}}},
    as_of: {type: 'string', format: 'date-time'}, snapshot_id: {type: ['string', 'null']}}});
export function validateEnvelope(operation, value) {
  const envelope = envelopeCheck(value);
  if (envelope.coverage.selected === null && !envelope.coverage.reasons.length) throw new ContractError('Unknown selection count needs a reason');
  // Read projections register the whole PageEnvelope. Small control operations
  // register their DTO and the HTTP adapter supplies the same outer envelope.
  operation.result(operation.envelopeOutput ? envelope : envelope.data);
  return freezeJson(envelope);
}
