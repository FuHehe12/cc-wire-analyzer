// feature_ids: PRO-05, SEQ-05, APP-02
import {freezeJson, stableJson} from './json.mjs';
import {normalizeParams} from '../services/contracts.mjs';
import {ContractError} from '../services/schema.mjs';
import {mergeFacetPages} from '../services/query.mjs';

// Draft and applied scopes are independent. Unknown filters must fail schema
// validation instead of silently broadening the query.
export function createFilterState({contracts, operationId = 'steps.list', initial = {}}) {
  const operation = contracts.get(operationId);
  const validate = value => {
    const scope = normalizeParams(operation, value);
    if (scope.since !== undefined && scope.until !== undefined && Date.parse(scope.since) >= Date.parse(scope.until)) throw new ContractError('Scope must have an increasing time range');
    return freezeJson(scope);
  };
  let applied = validate(initial), draft = applied, epoch = 0, facets = null;
  return Object.freeze({
    snapshot: () => freezeJson({applied, draft, epoch, facets, dirty: stableJson(draft) !== stableJson(applied)}),
    edit(patch) { draft = freezeJson({...draft, ...freezeJson(patch)}); },
    remove(field) { const next = {...draft}; delete next[field]; draft = freezeJson(next); },
    reset() { draft = applied; },
    apply() { applied = validate(draft); draft = applied; epoch++; facets = null; return freezeJson({scope: applied, epoch}); },
    restore(scope) { applied = validate(scope); draft = applied; epoch++; facets = null; },
    facetTicket() { return freezeJson({epoch, scopeKey: stableJson(applied)}); },
    receiveFacets(ticket, page, {append = false} = {}) {
      if (ticket.epoch !== epoch || ticket.scopeKey !== stableJson(applied)) return false;
      facets = append ? mergeFacetPages(facets, page) : freezeJson(page); return true;
    },
  });
}
