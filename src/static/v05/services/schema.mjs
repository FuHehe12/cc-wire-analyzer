// feature_ids: APP-04, NFR-08
// The supported JSON Schema subset is explicit. Unknown validation keywords fail
// at construction, so a newer backend cannot silently disable client validation.
import {copyJson, stableJson} from '../core/json.mjs';

export class ContractError extends Error {
  constructor(reason, path = '$') { super(`Contract mismatch at ${path}: ${reason}`); this.name = 'ContractError'; this.code = 'contract_invalid'; this.path = path; this.reason = reason; }
}
const metadata = new Set(['$schema', '$id', '$defs', 'title', 'description', 'default', 'examples', 'readOnly', 'writeOnly', 'deprecated', '$comment', 'contentEncoding', 'contentMediaType', 'x-header-encoding']);
const keywords = new Set(['$ref', 'type', 'const', 'enum', 'anyOf', 'oneOf', 'allOf', 'not', 'properties', 'propertyNames', 'required', 'additionalProperties', 'items', 'prefixItems', 'minItems', 'maxItems', 'uniqueItems', 'minLength', 'maxLength', 'pattern', 'format', 'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'multipleOf', 'minProperties', 'maxProperties']);
const types = new Set(['null', 'boolean', 'integer', 'number', 'string', 'array', 'object']);
const formats = new Set(['uuid', 'date-time', 'date', 'uri', 'uri-reference']);
function resolve(ref, document) {
  if (typeof ref !== 'string' || !ref.startsWith('#/')) throw new ContractError('External schema references are unsupported');
  let node = document;
  for (const key of ref.slice(2).split('/').map(x => x.replace(/~1/g, '/').replace(/~0/g, '~'))) {
    if (!node || !Object.hasOwn(node, key)) throw new ContractError('Schema reference is missing');
    node = node[key];
  }
  return node;
}
function matchesType(kind, value) {
  if (kind === 'null') return value === null;
  if (kind === 'array') return Array.isArray(value);
  if (kind === 'object') return value !== null && typeof value === 'object' && !Array.isArray(value);
  if (kind === 'integer') return Number.isSafeInteger(value);
  if (kind === 'number') return typeof value === 'number' && Number.isFinite(value);
  return typeof value === kind;
}
function dateValid(value, full) {
  if (!(full ? /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/i : /^\d{4}-\d{2}-\d{2}$/).test(value)) return false;
  const [year, month, day] = value.slice(0, 10).split('-').map(Number);
  const date = new Date(Date.UTC(year, month - 1, day));
  date.setUTCFullYear(year);
  return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day && (!full || Number.isFinite(Date.parse(value)));
}
export const isUuid = value => typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
function formatValid(format, value) {
  if (format === 'uuid') return isUuid(value);
  if (format === 'date-time') return dateValid(value, true);
  if (format === 'date') return dateValid(value, false);
  try { new URL(value, format === 'uri-reference' ? 'http://schema.invalid/' : undefined); return true; } catch { return false; }
}
export function compileSchema(source, {definitions = {}} = {}) {
  const schema = copyJson(source);
  const document = {...schema, $defs: {...copyJson(definitions), ...schema.$defs}};
  const visited = new Set();
  const inspect = node => {
    if (typeof node === 'boolean') return;
    if (!node || typeof node !== 'object' || Array.isArray(node)) throw new ContractError('Invalid schema node');
    if (visited.has(node)) return;
    visited.add(node);
    for (const key of Object.keys(node)) if (!metadata.has(key) && !keywords.has(key)) throw new ContractError(`Unsupported schema keyword ${key}`);
    if (node.$ref) inspect(resolve(node.$ref, document));
    if (node.type && !(Array.isArray(node.type) ? node.type : [node.type]).every(t => types.has(t))) throw new ContractError('Unsupported schema type');
    if (node.format && !formats.has(node.format)) throw new ContractError('Unsupported schema format');
    if (node.contentEncoding !== undefined && !['binary', 'base64'].includes(node.contentEncoding)) throw new ContractError('Unsupported content encoding');
    if(node['x-header-encoding']!==undefined&&node['x-header-encoding']!=='percent-encoded-utf8')throw new ContractError('Unsupported header encoding');
    if (node.pattern !== undefined) { try { new RegExp(node.pattern, 'u'); } catch { throw new ContractError('Invalid schema pattern'); } }
    for (const key of ['anyOf', 'oneOf', 'allOf', 'prefixItems']) if (node[key]) node[key].forEach(inspect);
    for (const key of ['not', 'items', 'additionalProperties', 'propertyNames']) if (node[key] !== undefined) inspect(node[key]);
    Object.values(node.properties || {}).forEach(inspect);
  };
  inspect(schema);
  function validate(node, value, path, depth) {
    if (depth > 100) throw new ContractError('Schema recursion limit', path);
    const fail = reason => { throw new ContractError(reason, path); };
    if (node === true) return;
    if (node === false) fail('Value is not allowed');
    if (node.$ref) validate(resolve(node.$ref, document), value, path, depth + 1);
    if (node.type && !(Array.isArray(node.type) ? node.type : [node.type]).some(kind => matchesType(kind, value))) fail('Unexpected value type');
    if (Object.hasOwn(node, 'const') && stableJson(node.const) !== stableJson(value)) fail('Constant differs');
    if (node.enum && !node.enum.some(item => stableJson(item) === stableJson(value))) fail('Value is outside the enum');
    const matching = variants => variants.filter(variant => { try { validate(variant, value, path, depth + 1); return true; } catch (e) { if (e instanceof ContractError) return false; throw e; } }).length;
    if (node.anyOf && matching(node.anyOf) === 0) fail('No schema variant matches');
    if (node.oneOf && matching(node.oneOf) !== 1) fail('Expected exactly one matching schema');
    if (node.allOf) node.allOf.forEach(item => validate(item, value, path, depth + 1));
    if (node.not && matching([node.not])) fail('Excluded schema matches');
    if (typeof value === 'string') {
      const length = [...value].length;
      if (length < (node.minLength ?? 0) || length > (node.maxLength ?? Infinity)) fail('String length is outside the bounds');
      if (node.pattern && !new RegExp(node.pattern, 'u').test(value)) fail('String pattern differs');
      if (node.format && !formatValid(node.format, value)) fail('String format differs');
    }
    if (typeof value === 'number') {
      if (value < (node.minimum ?? -Infinity) || value > (node.maximum ?? Infinity)) fail('Number is outside the bounds');
      if (node.exclusiveMinimum !== undefined && value <= node.exclusiveMinimum) fail('Number is below the exclusive bound');
      if (node.exclusiveMaximum !== undefined && value >= node.exclusiveMaximum) fail('Number is above the exclusive bound');
      if (node.multipleOf !== undefined && Math.abs(value / node.multipleOf - Math.round(value / node.multipleOf)) > 1e-10) fail('Number is not a valid multiple');
    }
    if (Array.isArray(value)) {
      if (value.length < (node.minItems ?? 0) || value.length > (node.maxItems ?? Infinity)) fail('Array length is outside the bounds');
      if (node.uniqueItems && new Set(value.map(stableJson)).size !== value.length) fail('Array members are duplicated');
      value.forEach((item, index) => {
        const rule = node.prefixItems?.[index] ?? node.items;
        if (rule !== undefined) validate(rule, item, `${path}[${index}]`, depth + 1);
      });
    } else if (value !== null && typeof value === 'object') {
      const keys = Object.keys(value);
      if (keys.length < (node.minProperties ?? 0) || keys.length > (node.maxProperties ?? Infinity)) fail('Object size is outside the bounds');
      for (const required of node.required || []) if (!Object.hasOwn(value, required)) fail(`Missing field ${required}`);
      for (const key of keys) {
        if (node.propertyNames !== undefined) validate(node.propertyNames, key, `${path}.<key>`, depth + 1);
        if (Object.hasOwn(node.properties || {}, key)) validate(node.properties[key], value[key], `${path}.${key}`, depth + 1);
        else if (node.additionalProperties === false) fail(`Unsupported field ${key}`);
        else if (node.additionalProperties !== undefined) validate(node.additionalProperties, value[key], `${path}.${key}`, depth + 1);
      }
    }
  }
  return value => { const clean = copyJson(value); validate(schema, clean, '$', 0); return clean; };
}
