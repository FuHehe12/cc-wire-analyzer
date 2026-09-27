// feature_ids: APP-02, REC-07, TOOL-02, NFR-07
import {freezeJson} from '../core/json.mjs';
import {createWriteIntent} from './http.mjs';
import {ContractError} from './schema.mjs';

// This is a headless action model. Focus trapping and native dialogs belong to
// the eventual selected visual shell. Hiding a dialog never cancels a write.
export function createActionDialog({api, contracts, uuid, onChange = () => {}}) {
  let state = freezeJson({visible: false, phase: 'closed', operationId: null, context: null, result: null, error: null});
  let intent = null, pending = null, disposed = false;
  const emit = patch => { state = freezeJson({...state, ...patch}); if (!disposed) onChange(state); };
  return Object.freeze({
    snapshot: () => state,
    prepare(operationId, options, context = {}) {
      if (disposed || pending) throw new ContractError('An action is already submitting or disposed');
      intent = createWriteIntent(contracts, operationId, options, {uuid});
      emit({visible: true, phase: 'ready', operationId, context: freezeJson(context), result: null, error: null});
    },
    submit() {
      if (pending) return pending;
      if (disposed || !intent || !['ready', 'outcome_unknown'].includes(state.phase)) return Promise.reject(new ContractError('Review the action before submitting'));
      emit({phase: 'submitting', error: null});
      pending = api.write(intent).then(result => {
        emit({phase: 'succeeded', result}); return result;
      }, error => {
        emit({phase: error.code === 'outcome_unknown' ? 'outcome_unknown' : error.code === 'revision_conflict' ? 'conflict' : 'failed', error: {code: error.code || 'connection_unavailable', requestId: error.requestId ?? null}});
        throw error;
      }).finally(() => { pending = null; });
      return pending;
    },
    hide() { emit({visible: false}); },
    show() { if (intent) emit({visible: true}); },
    discard() { if (pending || state.phase === 'outcome_unknown') throw new ContractError('Resolve the submitted action first'); intent = null; emit({visible: false, phase: 'closed', operationId: null, context: null, result: null, error: null}); },
    dispose() { disposed = true; },
  });
}
export function jobCancelIntent(contracts, job, {uuid} = {}) {
  if (!job.cancellable || !['queued', 'running'].includes(job.state)) throw new ContractError('This job cannot be cancelled');
  return createWriteIntent(contracts, 'ui.jobs.cancel', {path: {id: job.job_id}, body: {}}, {uuid});
}
export function jobRetryIntent(contracts, job, reviewed, {uuid} = {}) {
  if (!['failed', 'cancelled', 'interrupted'].includes(job.state) || reviewed.job_id !== job.job_id || reviewed.revision !== job.revision || reviewed.input_digest !== job.input_digest || reviewed.input_revision !== job.input_revision || reviewed.settings_revision !== job.settings_revision) throw new ContractError('Review the current job inputs before retrying');
  return createWriteIntent(contracts, 'ui.jobs.retry', {path: {id: job.job_id}, body: {expected_revision: job.revision}}, {uuid});
}
export function leaveSettingsDecision(groups) {
  const names = Object.entries(groups).filter(([, group]) => group.dirtyKeys.length > 0).map(([name]) => name);
  const saving = Object.values(groups).some(group => group.saving);
  return freezeJson({canLeave: !saving && names.length === 0, saving, dirtyGroups: names, choices: saving ? ['stay'] : names.length ? ['stay', 'save', 'discard'] : []});
}
