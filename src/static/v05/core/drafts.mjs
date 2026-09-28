// feature_ids: APP-02, CON-03, TOOL-03
export function snapshotDraftDirty(state) {
  const draft = state.snapshotDraft, saved = state.snapshots?.detail?.data?.snapshot;
  if (!draft || !saved || draft.id !== saved.prompt_snapshot_id) return false;
  return draft.name !== saved.name || draft.note !== saved.note ||
    draft.tags !== saved.tags.join(', ');
}
export function hasUnsavedChanges(state) {
  const transfer=state.management;
  return Boolean(state.annotation?.dirty || state.connections?.dirty || state.connections?.upstream?.trim() || state.preferenceDirty || snapshotDraftDirty(state) || state.upstreamDraft?.trim() || state.modelDirty || state.clients?.dirty || state.retention?.dirty || state.review?.prompt&&state.review.value.trim() ||
    ['choosing','saving'].includes(transfer?.download?.state) ||
    ['uploading','paused','outcome_unknown'].includes(transfer?.upload?.state));
}
export function installUnsavedFlag(host, readState) {
  Object.defineProperty(host, '__CCWA_HAS_UNSAVED_CHANGES__', {
    configurable: false, enumerable: false, get: () => hasUnsavedChanges(readState()),
  });
}
