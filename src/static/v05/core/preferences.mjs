// feature_ids: APP-02, NFR-07
import {freezeJson} from './json.mjs';

const fields = ['appearance', 'language', 'scale'];
function projection(settings) {
  const display = settings.display;
  if (!display || !Number.isSafeInteger(settings.revision)) throw new TypeError('Confirmed settings and revision are required');
  return freezeJson({version: 1, revision: settings.revision,
    ...Object.fromEntries(fields.map(key => [key, settings[key]])),
    display: {density: display.density, text_size: display.text_size,
      columns: {requests: {order: display.columns.requests.order, visible: display.columns.requests.visible, widths: display.columns.requests.widths}},
      layout: {list_fraction: display.layout.list_fraction, part_tree_width: display.layout.part_tree_width}}});
}
export function createPreferenceMirror({storage, validate, key = 'ccwa-v05-display-v1'}) {
  return Object.freeze({
    saveConfirmed(settings) {
      try { const value = projection(settings); validate(value); storage.setItem(key, JSON.stringify(value)); return {saved: true}; }
      catch { return {saved: false, reason: 'display_mirror_unavailable'}; }
    },
    load() {
      try {
        const text = storage.getItem(key);
        if (text === null) return {value: null, reason: null};
        if (typeof text !== 'string' || text.length > 65536) return {value: null, reason: 'display_mirror_invalid'};
        const value = JSON.parse(text);
        if (value.version !== 1) return {value: null, reason: 'display_mirror_invalid'};
        // Project again so a stale/foreign cache cannot restore extra secrets.
        const clean = projection(value); validate(clean);
        return {value: clean, reason: null};
      } catch { return {value: null, reason: 'display_mirror_invalid'}; }
    },
    clear() { try { storage.removeItem(key); return {cleared: true}; } catch { return {cleared: false, reason: 'display_mirror_unavailable'}; } },
  });
}
