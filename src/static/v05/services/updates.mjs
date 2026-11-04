import {errorSnapshot} from './errors.mjs';
// feature_ids: APP-01, APP-02, NFR-07
import {freezeJson} from '../core/json.mjs';
import {createReadChannel} from './query.mjs';
const active=job=>['queued','running','cancelling'].includes(job?.state);
export const cleanupRecovery=data=>Boolean(data?.recovery_required&&['completed','rolled_back','aborted'].includes(data.install_phase));
export const canReviewRecovery=data=>Boolean(data?.recovery_required&&(data.install_phase==='recovery_required'||cleanupRecovery(data)));
export function updateApplyGate(data,{native=false,runtime=null,dirty=false}={}){
  if(data?.recovery_required)return cleanupRecovery(data)?'update_cleanup_required':'update_recovery_required';
  if(!native)return 'update_native_required';
  if(data?.apply_reason==='source_run')return 'update_source_run';
  if(!data?.sha256_verified||!data?.download_id)return 'update_not_verified';
  if(!data.can_apply||!data.has_update)return 'update_cannot_apply';
  if(!runtime||!Number.isSafeInteger(runtime.runtime_revision)||runtime.recording_state==='recording'||runtime.recording_sessions?.length)return 'update_recording_block';
  if(dirty)return 'update_unsaved_block';
  return null;
}
export function createUpdatesController({api,contracts,write,watchJob,getRuntime,readRuntime,dirty=()=>false,native=()=>globalThis.pywebview?.api,onChange=()=>{},onError=()=>{}}){
  let state=freezeJson({status:'idle',data:null,job:null,busy:false,review:null,error:null,applying:false}),disposed=false,watched=null;
  const channel=createReadChannel(),publish=patch=>{if(!disposed){state=freezeJson({...state,...patch});onChange(state);}};
  const fail=error=>{publish({error:errorSnapshot(error),review:null});onError(error);};
  function watch(job){publish({job});if(!active(job)||watched===job.job_id)return;watched=job.job_id;const done=()=>{if(disposed)return;watched=null;load().catch(fail);};watchJob(job,done,done);}
  async function load(){
    if(disposed||!contracts.has('ui.update.status'))return null;
    const ticket=channel.begin('update-status');let accepted=null;publish({status:'loading',error:null});
    await channel.settle(ticket,signal=>api.read('ui.update.status',{signal}),page=>{accepted=page.data;publish({status:'ready',data:accepted});},error=>{publish({status:'error'});fail(error);});
    if(!accepted||!channel.matches(ticket))return null;
    if(accepted.job_id){const page=await api.read('jobs.get',{path:{id:accepted.job_id},signal:ticket.signal});if(channel.matches(ticket))watch(page.data);}
    return channel.matches(ticket)?accepted:null;
  }
  async function submit(action){if(state.busy||active(state.job)||state.data?.recovery_required)return;if(!contracts.has(`ui.update.${action}`))throw Object.assign(Error('Update operation unavailable'),{code:'capability_unavailable'});publish({busy:true,review:null,error:null});try{const page=await write(`ui.update.${action}`,{});if(page)watch(page.data);}catch(error){fail(error);}finally{publish({busy:false});}}
  function gate(){return updateApplyGate(state.data,{native:typeof native()?.install_update==='function',runtime:getRuntime(),dirty:dirty()});}
  return Object.freeze({snapshot:()=>state,load,check:()=>submit('check'),
    download(){if(!state.data?.has_update)throw Object.assign(Error('Check for an available version first'),{code:'revision_conflict'});return submit('download');},
    async cancel(){const job=state.job;if(!active(job)||!job.cancellable||!contracts.has('ui.jobs.cancel')||state.busy)return;publish({busy:true});try{const page=await write('ui.jobs.cancel',{}, {id:job.job_id});if(page)watch(page.data);}catch(error){fail(error);}finally{publish({busy:false});}},
    async review(){if(state.busy||active(state.job))return;publish({busy:true,review:null,error:null});try{if(!await load())return;const runtime=await readRuntime(),reason=gate();if(reason)throw Object.assign(Error(reason),{code:reason});publish({review:{download_id:state.data.download_id,version:state.data.latest_version,expected_runtime_revision:runtime.runtime_revision}});}catch(error){fail(error);}finally{publish({busy:false});}},
    dismiss(){if(!state.busy)publish({review:null,recoveryReview:null});},
    reviewRecovery(){if(!state.busy&&canReviewRecovery(state.data))publish({recoveryReview:{error:state.data.install_error}});},
    async acknowledge(){if(!state.recoveryReview||state.busy)return;publish({busy:true});try{await write('ui.update.acknowledge',{expected_install_error:state.recoveryReview.error});publish({recoveryReview:null});await load();}catch(error){fail(error);}finally{publish({busy:false});}},
    async apply(){const review=state.review;if(!review||state.busy)return;const reason=gate();if(reason||review.download_id!==state.data.download_id||review.expected_runtime_revision!==getRuntime()?.runtime_revision){fail(Object.assign(Error(reason||'Runtime or package changed; review again'),{code:reason||'revision_conflict'}));return;}publish({busy:true,error:null});try{const result=await native().install_update({download_id:review.download_id,expected_runtime_revision:review.expected_runtime_revision});if(result?.ok!==true)throw Object.assign(Error(result?.code||'native_update_failed'),{code:result?.code||'capability_unavailable',details:result?.details});publish({applying:true,review:null});}catch(error){fail(error);}finally{publish({busy:false});}},
    async releases(){const bridge=native();if(typeof bridge?.open_releases!=='function')return;const result=await bridge.open_releases();if(result?.opened!==true)fail(Object.assign(Error('Release page could not be opened'),{code:'capability_unavailable'}));},
    dispose(){disposed=true;channel.dispose();},
  });
}
