// feature_ids: APP-02, PRO-05, SEQ-05, TOOL-07, NFR-07
import {freezeJson} from '../core/json.mjs';
import {ContractError} from './schema.mjs';
import {normalizeParams, operationPath} from './contracts.mjs';

export function createReadChannel() {
  let epoch = 0, current = null, disposed = false;
  const matches = ticket => !disposed && current?.key === ticket.key && current.epoch === ticket.epoch && !current.signal.aborted;
  return Object.freeze({
    begin(key) {
      if (disposed) throw new Error('Read channel is disposed');
      current?.controller.abort();
      const controller = new AbortController();
      current = {key, epoch: ++epoch, controller, signal: controller.signal};
      return Object.freeze({key, epoch, signal: controller.signal});
    },
    matches,
    async settle(ticket, read, receive, failed) {
      try { const result = await read(ticket.signal); if (matches(ticket)) receive(result, ticket); }
      catch (error) { if (matches(ticket) && error.name !== 'AbortError') failed(error, ticket); }
    },
    cancel() { current?.controller.abort(); },
    dispose() { disposed = true; current?.controller.abort(); current = null; },
  });
}
export function continuation(contracts, operationId, link, origin) {
  const operation = contracts.get(operationId);
  if (operation.spec.method !== 'GET' || typeof link !== 'string') throw new ContractError('Continuation must target a registered read');
  const base = new URL(origin);
  let url;
  try { url = new URL(link, base); } catch { throw new ContractError('Invalid continuation link'); }
  if (url.origin !== base.origin || url.username || url.password || url.hash) throw new ContractError('Continuation must stay on the service origin');
  const names = [];
  const expression = operation.spec.path.split(/(\{[a-z_]+\})/g).map(piece => {
    if (piece.startsWith('{')) { names.push(piece.slice(1, -1)); return '([^/]+)'; }
    return piece.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }).join('');
  const matched = url.pathname.match(new RegExp(`^${expression}$`));
  if (!matched) throw new ContractError('Continuation changes the operation');
  const path = {};
  names.forEach((name, i) => { try { path[name] = decodeURIComponent(matched[i + 1]); } catch { throw new ContractError('Invalid continuation encoding'); } });
  operationPath(operation, path);
  const params = {};
  const properties = operation.spec.params_schema.properties;
  for (const key of new Set(url.searchParams.keys())) {
    const schema = properties[key];
    if (!schema) throw new ContractError('Unsupported continuation parameter');
    const values = url.searchParams.getAll(key);
    if (schema.type !== 'array' && values.length !== 1) throw new ContractError('Duplicate continuation parameter');
    if (schema.type === 'array') params[key] = values;
    else if (schema.type === 'integer' && /^-?\d+$/.test(values[0])) params[key] = Number(values[0]);
    else if (schema.type === 'boolean' && ['true', 'false'].includes(values[0])) params[key] = values[0] === 'true';
    else params[key] = values[0];
  }
  return freezeJson({path, params: normalizeParams(operation, params)});
}
export function pageMetadata(page, {cacheKey, itemIds, annotationRevision = null}) {
  return freezeJson({cacheKey, itemIds, asOf: page.as_of, snapshotId: page.snapshot_id, coverage: page.coverage, next: page.next, annotationRevision});
}
export function textContinuation(page) {
  const links=[...new Set([page.next.page,...page.next.parts].filter(Boolean))];
  if(links.length>1||links.some(link=>typeof link!=='string'))throw new ContractError('A text part has ambiguous continuations');
  return links[0]||null;
}
export function validateSnapshotText(page, offset, total) {
  const body=page.data, size=[...body.text].length, end=offset+size;
  if(!Number.isSafeInteger(offset)||offset<0||!Number.isSafeInteger(total)||body.total_chars!==total||
    body.offset_chars!==offset||body.length_chars!==size||end>total||body.truncated!==(end<total)||
    Boolean(page.next.page)!==body.truncated||body.next_offset_chars!==(end<total?end:null)||(end<total&&!size)){
    throw new ContractError('Snapshot text range or continuation changed');
  }
  return end;
}
export function mergeFacetPages(previous, incoming) {
  const facets = new Map((previous?.facets || []).map(facet => [facet.field, facet]));
  for (const facet of incoming.facets) {
    const values = new Map((facets.get(facet.field)?.items || []).map(item => [item.value, item]));
    facet.items.forEach(item => values.set(item.value, item));
    facets.set(facet.field, {...facet, items: [...values.values()]});
  }
  return freezeJson({...incoming, facets: [...facets.values()]});
}
export function updateVocabulary(current, incoming) {
  if (incoming.unchanged) {
    if (!current || current.version !== incoming.version) throw new ContractError('Unchanged vocabulary requires a matching cache');
    return current;
  }
  return freezeJson(incoming);
}
