// feature_ids: APP-02, NFR-08
// Shared finite JSON boundary; never serialize user objects or invoke toJSON.
export function copyJson(value, depth = 0) {
  if (depth > 80) throw new TypeError('JSON nesting exceeds the supported limit');
  if (value === null || typeof value === 'boolean') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string') {
    if (!value.isWellFormed()) throw new TypeError('Invalid Unicode scalar');
    return value;
  }
  if (value && typeof value === 'object' && Object.getOwnPropertySymbols(value).length) throw new TypeError('JSON symbol keys are unsupported');
  if (Array.isArray(value)) {
    const descriptors = Object.getOwnPropertyDescriptors(value);
    if (Object.keys(descriptors).length !== value.length + 1) throw new TypeError('JSON arrays must be dense without extra keys');
    return Array.from({length: value.length}, (_, index) => {
      const descriptor = descriptors[index];
      if (!descriptor || !Object.hasOwn(descriptor, 'value')) throw new TypeError('JSON accessors are unsupported');
      return copyJson(descriptor.value, depth + 1);
    });
  }
  if (value && Object.getPrototypeOf(value) === Object.prototype) {
    const output = {};
    for (const [key, descriptor] of Object.entries(Object.getOwnPropertyDescriptors(value))) {
      if (!Object.hasOwn(descriptor, 'value')) throw new TypeError('JSON accessors are unsupported');
      Object.defineProperty(output, copyJson(key), {value: copyJson(descriptor.value, depth + 1), enumerable: true, writable: true, configurable: true});
    }
    return output;
  }
  throw new TypeError('Expected finite JSON data');
}
export function freezeJson(value) {
  const result = copyJson(value);
  const freeze = item => {
    if (item && typeof item === 'object') { Object.values(item).forEach(freeze); Object.freeze(item); }
    return item;
  };
  return freeze(result);
}
export function stableJson(value) {
  const normalize = item => Array.isArray(item) ? item.map(normalize) : item && typeof item === 'object'
    ? Object.fromEntries(Object.keys(item).sort().map(key => [key, normalize(item[key])])) : item;
  return JSON.stringify(normalize(copyJson(value)));
}
export function byteLength(value) { return new TextEncoder().encode(typeof value === 'string' ? value : stableJson(value)).byteLength; }
export function objectRef(value) {
  const ref = freezeJson(value);
  if (!ref || typeof ref.source_id !== 'string' || !ref.source_id || typeof ref.id !== 'string' || !ref.id || typeof ref.type !== 'string' || !ref.type) throw new TypeError('An object needs a fixed source, type and identifier');
  return ref;
}
