// feature_ids: APP-02, PRO-05, TOOL-07, NFR-08
import {freezeJson, objectRef} from '../core/json.mjs';
import {translate as t} from '../i18n/messages.mjs';

export function operationAvailability(contracts, operationId, {uiSession = false} = {}) {
  if (!contracts.has(operationId)) return Object.freeze({enabled: false, reasonKey: 'unavailable'});
  const {spec} = contracts.get(operationId);
  const needsUi = spec.audience === 'ui' || spec.method === 'POST';
  return Object.freeze({enabled: !needsUi || uiSession, reasonKey: needsUi && !uiSession ? 'desktop' : null});
}
export function requestRow(step, language = 'zh') {
  const changes = step.changes.parameters;
  const statusKey = ['pending', 'ok', 'upstream_error', 'network_error', 'cancelled', 'interrupted'].includes(step.status) ? step.status : 'unknown';
  return freezeJson({ref: objectRef({source_id: step.source_id, type: 'step', id: step.step_id}),
    ingestSeq: step.ingest_seq, startedAt: step.started_at, client: step.client, model: step.model,
    status: {key: step.status, label: t(statusKey, language)}, captureState: step.capture_state, parseState: step.parse_state,
    usage: Object.fromEntries(Object.entries(step.usage).map(([key, value]) => [key, {value, text: value === null ? t('not_recorded', language) : String(value)}])),
    parameters: {state: changes.state, text: t(changes.state === 'same' ? 'no_change' : changes.state === 'changed' ? 'changed' : 'unknown', language, {names: changes.changed_names.join(', ')}), comparedStepId: changes.compared_step_id},
    star: {value: step.annotation.star, revision: step.annotation.revision, label: t(step.annotation.star ? 'starred' : 'unstarred', language)},
    membership: {state: step.membership, sessionId: step.session_id, turnId: step.turn_id, actorId: step.actor_id}, preview: step.preview});
}
export function requestListModel(query, cache, language = 'zh') {
  const pages = query.pages.map(page => cache.get(page.cacheKey));
  const missing = pages.some(page => page === undefined);
  const key = missing ? 'failed' : ({loading: 'loading', refreshing: 'refreshing', empty: 'empty', partial: 'partial', error: 'failed', 'stale-error': 'stale'})[query.status];
  // Preserve server ingestion order; never sort by displayed timestamps.
  const rows = pages.filter(Boolean).flatMap(page => page.data.items.map(step => requestRow(step, language)));
  const notice = query.changeNotice;
  return freezeJson({rows, status: missing ? 'cache-miss' : query.status, statusText: key ? t(key, language) : null,
    asOf: query.asOf, coverage: query.coverage, canLoadMore: !missing && Boolean(query.next?.page),
    newText: notice?.new_count > 0 ? t(notice.complete ? 'new_exact' : 'new_lower_bound', language, {count: notice.new_count}) : null});
}
export function jobModel(job, contracts, language = 'zh', {uiSession = false} = {}) {
  const terminal = ['succeeded', 'failed', 'cancelled', 'interrupted'].includes(job.state);
  const cancel = operationAvailability(contracts, 'ui.jobs.cancel', {uiSession});
  const retry = operationAvailability(contracts, 'ui.jobs.retry', {uiSession});
  const ratio = job.total_units === null || job.total_units === 0 ? null : Math.min(1, job.completed_units / job.total_units);
  return freezeJson({jobId: job.job_id, state: job.state, label: t(job.state === 'failed' ? 'job_failed' : job.state, language),
    phase: job.phase, progress: {completed: job.completed_units, total: job.total_units, unit: job.unit, ratio}, terminal,
    cancel: {enabled: cancel.enabled && job.cancellable && !terminal && job.state !== 'cancelling', reasonKey: !cancel.enabled ? cancel.reasonKey : !job.cancellable ? 'not_cancellable' : null},
    retry: {enabled: retry.enabled && ['failed', 'cancelled', 'interrupted'].includes(job.state), requiresReview: true},
    resultRef: job.result_ref, objectRef: job.object_ref, error: job.error});
}
