// feature_ids: APP-02, NFR-08
export const escapeText = value => String(value ?? '').replace(/[&<>"']/g, character => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[character]));
export const button = (label, action, data = '', extra = '') => `<button type="button" data-action="${escapeText(action)}" data-value="${escapeText(data)}" aria-label="${escapeText(label)}" ${extra}>${escapeText(label)}</button>`;
