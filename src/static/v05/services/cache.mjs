// feature_ids: APP-02, PRO-05, NFR-08
import {freezeJson, byteLength, stableJson} from '../core/json.mjs';

export function cacheKey({operation, params, ref = null, asOf = null, versions = {}, representation = 'structured', range = null}) {
  if (typeof operation !== 'string' || !params) throw new TypeError('Cache identity needs operation and normalized parameters');
  return stableJson({operation, params, ref, asOf, versions, representation, range});
}
export function createCache({structuredBytes = 24 * 1024 * 1024, textBytes = 8 * 1024 * 1024} = {}) {
  const budgets = {structured: structuredBytes, text: textBytes};
  for (const value of Object.values(budgets)) if (!Number.isSafeInteger(value) || value < 0) throw new TypeError('Invalid cache budget');
  const entries = new Map();
  const used = {structured: 0, text: 0};
  const drop = key => { const item = entries.get(key); if (item) { used[item.kind] -= item.bytes; entries.delete(key); } };
  return Object.freeze({
    get(key) {
      const item = entries.get(key);
      if (!item || item.invalid) return undefined;
      entries.delete(key); entries.set(key, item);
      return item.value;
    },
    set(key, value, {kind = 'structured', tags = []} = {}) {
      if (!Object.hasOwn(budgets, kind)) throw new TypeError('Unknown cache segment');
      const clean = freezeJson(value);
      if (!Array.isArray(tags) || !tags.every(tag => typeof tag === 'string')) throw new TypeError('Cache tags must be strings');
      const bytes = byteLength(clean) + byteLength(key) + byteLength(tags);
      if (bytes > budgets[kind] || entries.get(key)?.pins) return false;
      drop(key);
      for (const [candidate, item] of entries) {
        if (used[kind] + bytes <= budgets[kind]) break;
        if (item.kind === kind && item.pins === 0) drop(candidate);
      }
      if (used[kind] + bytes > budgets[kind]) return false;
      entries.set(key, {value: clean, kind, bytes, tags: new Set(tags), pins: 0, invalid: false});
      used[kind] += bytes;
      return true;
    },
    pin(key) {
      const item = entries.get(key);
      if (!item || item.invalid) return () => {};
      item.pins++;
      let released = false;
      return () => { if (!released) { released = true; item.pins--; if (item.pins === 0 && item.invalid && entries.get(key) === item) drop(key); } };
    },
    invalidate(tags) {
      const match = new Set(tags);
      for (const [key, item] of entries) if ([...item.tags].some(tag => match.has(tag))) {
        if (item.pins) item.invalid = true;
        else drop(key);
      }
    },
    clear() { entries.clear(); used.structured = 0; used.text = 0; },
    stats: () => Object.freeze({entries: entries.size, ...used}),
  });
}
