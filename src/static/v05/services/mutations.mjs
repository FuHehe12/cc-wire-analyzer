// feature_ids: REC-07, REC-08, APP-02, APP-03, NFR-07
import {freezeJson} from '../core/json.mjs';
import {createWriteIntent} from './http.mjs';
import {ContractError} from './schema.mjs';

export function deletionIntent(contracts, operationId, preview, {now = Date.now, uuid} = {}) {
  if (!['ui.storage.delete', 'ui.snapshots.delete'].includes(operationId)) throw new ContractError('Expected a deletion operation');
  if (!preview || typeof preview.preview_token !== 'string' || !preview.preview_token || !Number.isFinite(Date.parse(preview.expires_at)) || Date.parse(preview.expires_at) <= now()) throw new ContractError('Deletion preview expired or unavailable');
  // Freeze the approved token. Scope/selection never participates in submission.
  return createWriteIntent(contracts, operationId, {body: {preview_token: preview.preview_token}}, {uuid});
}
export function runtimeIntent(contracts, operationId, runtime, body = {}, {path = {}, uuid} = {}) {
  if (!['recording.start', 'recording.stop', 'ui.lines.release', 'ui.service.stop'].includes(operationId)) throw new ContractError('Expected a runtime operation');
  if (!Number.isSafeInteger(runtime.runtime_revision) || runtime.runtime_revision < 0) throw new ContractError('Runtime revision is required');
  if (Object.hasOwn(body, 'expected_runtime_revision')) throw new ContractError('Runtime revision comes from the approved snapshot');
  return createWriteIntent(contracts, operationId, {path, body: {...freezeJson(body), expected_runtime_revision: runtime.runtime_revision}}, {uuid});
}
export function settingsIntent(contracts, {group, revision, patch}, {uuid} = {}) {
  if (!Number.isSafeInteger(revision) || revision < 0 || typeof group !== 'string') throw new ContractError('Settings group and revision are required');
  return createWriteIntent(contracts, 'ui.config.save', {body: {expected_revision: revision, changes: {[group]: freezeJson(patch)}}}, {uuid});
}
// Native detach deliberately has no recording.stop adapter here. It is a
// separate desktop lifecycle operation scoped to its own control session.
