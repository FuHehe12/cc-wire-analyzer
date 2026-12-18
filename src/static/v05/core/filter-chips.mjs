// feature_ids: APP-02, REC-04, REC-09
// Pure helpers for interactive filter chips (multi-select toggles without Ctrl-click).
export const MULTI_FILTER_FIELDS = ['client', 'protocol', 'provider', 'model', 'kind', 'status'];
export const SCALAR_FILTER_FIELDS = ['tool', 'star', 'session', 'exclude_session', 'client_session_id'];

export function toggleFacetValue(filters, field, value) {
  if (field === 'tool') return filters.tool === value ? '' : value;
  const current = Array.isArray(filters[field]) ? filters[field] : filters[field] ? [filters[field]] : [];
  return current.includes(value) ? current.filter(item => item !== value) : [...current, value];
}

export function clearAllFilters(filters) {
  const next = {...filters};
  for (const field of MULTI_FILTER_FIELDS) next[field] = [];
  for (const field of SCALAR_FILTER_FIELDS) next[field] = '';
  return next;
}

export function activeFilterEntries(filters) {
  const entries = [];
  for (const field of MULTI_FILTER_FIELDS) {
    const values = Array.isArray(filters[field]) ? filters[field] : String(filters[field] ?? '').split(',').map(v => v.trim()).filter(Boolean);
    for (const value of values) entries.push({field, value});
  }
  for (const field of SCALAR_FILTER_FIELDS) {
    const value = String(filters[field] ?? '').trim();
    if (value) entries.push({field, value});
  }
  return entries;
}

export function removeFilterEntry(filters, field, value) {
  const next = {...filters};
  if (MULTI_FILTER_FIELDS.includes(field)) {
    const current = Array.isArray(filters[field]) ? filters[field] : String(filters[field] ?? '').split(',').map(v => v.trim()).filter(Boolean);
    next[field] = current.filter(item => item !== value);
  } else if (SCALAR_FILTER_FIELDS.includes(field)) {
    next[field] = '';
  }
  return next;
}
