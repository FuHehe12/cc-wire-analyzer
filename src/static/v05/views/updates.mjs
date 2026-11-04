import {panelError} from './panel-error.mjs';
// feature_ids: APP-01, APP-02, NFR-08
import {escapeText as e,button} from './html.mjs';
import {updateApplyGate,cleanupRecovery,canReviewRecovery} from '../services/updates.mjs';
import {hasUnsavedChanges} from '../core/drafts.mjs';
const phaseLabel=(phase,t)=>{try{return t('update_install_'+phase);}catch{return phase;}};
function installStatus(data,state,t){
  if(!data?.install_phase)return '';
  const error=data.install_error?panelError({code:data.install_error},state,t):'';
  return `<p class="coverage">${t('update_install_phase')}：${e(phaseLabel(data.install_phase,t))}${error&&data.install_phase!=='aborted'?` · ${error}`:''}</p>${error&&data.install_phase==='aborted'?`<details><summary>${t('update_archived_reason')}</summary><p>${error}</p></details>`:''}`;
}
function recoveryStatus(data,model,state,t,b){
  if(!data?.recovery_required)return '';
  const cleanup=cleanupRecovery(data);
  let html=`<p class="error">${t(cleanup?'update_cleanup_required':'update_recovery_required')}</p>`;
  if(!canReviewRecovery(data))return html;
  if(!cleanup)html+=`<p>${t('update_manual_recovery')}</p>`;
  html+=b(t(cleanup?'update_cleanup_review':'update_recovery_review'),'update-recovery-review',state.authorized&&!model.busy);
  if(model.recoveryReview)html+=`<section role="group"><p>${t(cleanup?'update_cleanup_notice':'update_acknowledge_notice')}</p>${b(t('update_acknowledge'),'update-acknowledge',state.authorized&&!model.busy)}${b(t('dismiss'),'update-dismiss',!model.busy)}</section>`;
  return html;
}
export function renderUpdates(state,t){
  if(!state.contracts.has('ui.update.status'))return '';
  const model=state.updates,data=model?.data,job=state.jobs.find(item=>item.job_id===(model?.job?.job_id||data?.job_id))||model?.job;
  const active=['queued','running','cancelling'].includes(job?.state),busy=model?.busy||active||data?.recovery_required,gate=updateApplyGate(data,{native:state.nativeUpdate,runtime:state.runtime,dirty:hasUnsavedChanges(state)}),review=model?.review;
  const b=(label,action,enabled=true)=>button(label,action,'',`class="raised" ${enabled?'':'disabled'}`);
  const phase=model?.applying?'update_applying':active?(job.operation_id==='ui.update.check'?'update_checking':'update_downloading'):data?.sha256_verified?'update_ready':data?.phase==='checked'?(data.has_update?'update_available':'update_current_latest'):data?.phase==='error'?'update_failed':'update_idle';
  return `<section class="form-sheet"><h2>${t('update_title')}</h2><p>${t('update_explicit')}</p>${!state.authorized?`<p>${t('desktop_needed')}</p>`:''}<p role="status">${t(model?.status==='loading'?'loading':phase)}</p>${installStatus(data,state,t)}${recoveryStatus(data,model,state,t,b)}${data?`<p>${t('update_current')} <strong>${e(data.current_version)}</strong> · ${t('update_latest')} <strong>${e(data.latest_version||'—')}</strong></p>${data.apply_reason==='source_run'?`<p class="coverage">${t('update_source_run')}</p>`:''}${data.asset_name?`<p class="mono">${e(data.asset_name)}</p>`:''}${active&&job.operation_id==='ui.update.download'&&job.unit==='bytes'?`<progress value="${job.completed_units}" ${job.total_units===null?'':`max="${Math.max(1,job.total_units)}"`}></progress><span>${job.completed_units} / ${job.total_units??'—'} B</span>`:''}${data.notes?`<details open><summary>${t('update_notes')}</summary><pre class="evidence-text">${e(data.notes)}</pre></details>`:''}`:''}${model?.error||data?.last_error?`<p class="error">${panelError(model?.error||{code:data.last_error,reason:data.last_error_reason},state,t)}</p>`:''}<div class="management-actions">${b(t('update_check'),'update-check',state.authorized&&!busy&&state.contracts.has('ui.update.check'))}${b(t('update_download'),'update-download',state.authorized&&data?.has_update&&!busy&&state.contracts.has('ui.update.download'))}${b(t('update_apply'),'update-review',state.authorized&&!busy&&!gate)}${b(t('update_release'),'update-releases',state.nativeRelease)}${b(t('refresh'),'update-refresh',state.authorized&&!model?.busy)}${active?b(t('cancel_job'),'update-cancel',job.cancellable&&job.state!=='cancelling'&&!model?.busy):''}</div>${gate&&data?.sha256_verified?`<p>${t(gate)}</p>`:''}${review?`<section class="analysis-branch" role="group" aria-label="${t('update_apply')}"><h3>${t('update_latest')} ${e(review.version)}</h3><p>${t('update_review_notice')}</p>${b(t('update_apply_confirm'),'update-apply',!busy&&!gate)}${b(t('dismiss'),'update-dismiss',!model.busy)}</section>`:''}</section>`;
}
