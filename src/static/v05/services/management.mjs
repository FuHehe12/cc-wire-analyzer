import {errorSnapshot} from './errors.mjs';
// feature_ids: REC-07, REC-08, TOOL-03, APP-06, NFR-07
import {createUploadSession} from './upload.mjs';
import {downloadTo,rawTo} from './download.mjs';
import {chooseFileSink,saveMode} from './save-file.mjs';
import {freezeJson} from '../core/json.mjs';
import {ContractError} from './schema.mjs';
export function reviewPreview(domain,kind,preview) {
  if(!['storage','snapshots'].includes(domain)||!['import','delete'].includes(kind)||
      !/^[0-9a-f-]{36}$/i.test(preview?.preview_token)||!Number.isSafeInteger(preview.expires_at)||
      (preview.bytes!==undefined&&(!Number.isSafeInteger(preview.bytes)||preview.bytes<0)))throw new ContractError('Invalid management preview');
  if(kind==='import'&&(preview.validation?.state!=='verified'||typeof preview.can_commit!=='boolean'||!Array.isArray(preview.conflicts)))throw new ContractError('Import validation is incomplete');
  const objects=kind==='import'&&domain==='storage'?preview.days:preview.object_ids;
  if(!Array.isArray(objects))throw new ContractError('Preview has no frozen object list');
  return freezeJson({domain,kind,...preview,bytes:preview.bytes??null,object_ids:objects,count:preview.count??objects.length});
}
export function createManagementController({api,contracts,write,watchJob,onChange=()=>{},onFinished=()=>{},refreshSources=()=>{},host=globalThis,now=()=>Date.now()*1000}) {
  let disposed=false,upload=null,downloadAbort=null,pendingDownload=null,importEpoch=0,downloadEpoch=0;
  let state=freezeJson({upload:null,uploadDomain:null,phase:'idle',preview:null,previewJob:null,download:null,exportState:'idle',exportFile:null,error:null});
  const publish=patch=>{if(disposed)return;state=freezeJson({...state,...patch});onChange(state);};
  const fail=error=>publish({phase:'error',error:errorSnapshot(error)});
  const observe=(job,finished,failed)=>watchJob(job,async result=>{if(!disposed)try{await finished(result);}catch(error){fail(error);throw error;}},failed||(()=>publish({phase:'error',error:{code:'preparation_failed'}})));
  async function preparePreview() {
    if(state.previewJob)return;
    const domain=state.uploadDomain,epoch=importEpoch,uploadId=upload.snapshot().uploadId;
    publish({phase:'validating',error:null});
    const page=await write(`ui.${domain}.import.preview`,{upload_id:uploadId});
    if(!page||disposed||epoch!==importEpoch)return;
    publish({previewJob:page.data.job_id});
    observe(page.data,job=>{if(epoch!==importEpoch)return;const expected=domain==='snapshots'?'snapshot_import_preview':'storage_import_preview';if(job.result_ref?.kind!==expected)throw new ContractError('Unexpected import preview result');publish({phase:'review',preview:reviewPreview(domain,'import',job.result_ref.preview)});});
  }
  function finishPreview(phase) {
    if(state.preview?.kind==='import'&&state.upload?.state==='complete'){
      upload?.dispose();upload=null;
      publish({phase,preview:null,upload:null,uploadDomain:null,previewJob:null});
    }else publish({phase,preview:null});
  }
  async function runDownload(descriptor,rawOptions) {
    if(pendingDownload)return pendingDownload;
    downloadAbort=new AbortController();const signal=downloadAbort.signal,epoch=++downloadEpoch;
    const report=patch=>{if(epoch===downloadEpoch)publish(patch);};
    publish({download:{state:'choosing',filename:descriptor.filename,received:0,total:descriptor.size??null},error:null});
    // Picker invocation remains synchronous with the initiating user click.
    const choice=rawOptions&&saveMode(host)==='bounded'?null:chooseFileSink(descriptor.filename,{host,size:descriptor.size??null,signal});
    pendingDownload=(async()=>{
      let sink=null,started=false;
      try {
        let first=null;sink=choice?await choice:null;
        if(choice&&sink===null){report({download:null});return;}
        if(!choice){first=await api.readRaw('steps.raw',{...rawOptions,signal});const size=first.range.total??(first.range.end===0?0:null);sink=await chooseFileSink(descriptor.filename,{host,size,signal});}
        signal.throwIfAborted();
        const options={signal,first,onProgress:progress=>report({download:{...state.download,...progress,state:'saving'}})};
        started=true;report({download:{...state.download,state:'saving'}});
        const result=await (rawOptions?rawTo(api,rawOptions,sink,options):downloadTo(api,descriptor,sink,options));
        if(!rawOptions&&descriptor.download_id===state.exportFile?.download_id){
          report({exportState:'saved',download:null});
        }else report({download:{...state.download,state:'saved',received:result.size,total:result.size}});
        return result;
      } catch(error) {
        if(sink&&!started)try{await sink.abort();}catch{error.cleanupFailed=true;}
        report({download:{...state.download,state:signal.aborted||error.name==='AbortError'?'cancelled':'error'},error:signal.aborted||error.name==='AbortError'?null:{code:error.code||error.name}});
        if(error.name!=='AbortError')throw error;
      } finally {if(epoch===downloadEpoch){pendingDownload=null;downloadAbort=null;}}
    })();return pendingDownload;
  }
  return Object.freeze({snapshot:()=>state,
    async rebuild(body) {
      if(!contracts.has('ui.storage.rebuild'))throw new ContractError('Rebuild capability is unavailable');
      if(state.rebuildState==='running')return;
      publish({rebuildState:'running',error:null});
      try {
        const page=await write('ui.storage.rebuild',body);
        if(!page){publish({rebuildState:'idle'});return;}
        watchJob(page.data,async job=>{if(disposed)return;publish({rebuildState:'complete'});await onFinished('storage','rebuild',job);},
          job=>{if(!disposed)publish({rebuildState:'error',error:{code:job?.error?.code||'preparation_failed'}});});
      } catch(error) {publish({rebuildState:'error'});fail(error);throw error;}
    },
    async importFile(domain,file) {
      if(!['storage','snapshots'].includes(domain)||!contracts.has(`ui.${domain}.import.preview`))throw new ContractError('Import capability is unavailable');
      const epoch=++importEpoch;upload?.dispose();publish({uploadDomain:domain,phase:'uploading',preview:null,previewJob:null,error:null});
      const current=createUploadSession({api,contracts,file,onChange:value=>{if(epoch===importEpoch)publish({upload:value});}});upload=current;
      try{await current.resume();if(!disposed&&epoch===importEpoch)await preparePreview();}catch(error){if(epoch===importEpoch)fail(error);throw error;}
    },
    pauseUpload(){upload?.pause();},
    async resumeUpload(){if(!upload)return;const epoch=importEpoch;try{await upload.resume();if(!disposed&&epoch===importEpoch)await preparePreview();}catch(error){if(epoch===importEpoch)fail(error);throw error;}},
    async previewDelete(domain,body) {const page=await write(`ui.${domain}.delete.preview`,body);if(page)publish({phase:'review',preview:reviewPreview(domain,'delete',page.data),error:null});},
    async confirmPreview(token) {
      const preview=state.preview;
      if(!preview||token!==preview.preview_token||preview.expires_at<=now())throw Object.assign(new Error('Preview expired'),{code:'preview_expired'});
      if(preview.kind==='import'&&!preview.can_commit)throw new ContractError('Conflicting import cannot commit');
      if(state.phase==='committing')return;
      publish({phase:'committing',error:null});
      try{
        const page=await write(`ui.${preview.domain}.${preview.kind}`,{preview_token:preview.preview_token});
        if(page)observe(page.data,async job=>{
          if(state.preview?.preview_token===preview.preview_token)finishPreview('complete');
          if(preview.domain==='storage'&&preview.kind==='import')await refreshSources();
          if(!disposed)await onFinished(preview.domain,preview.kind,job);
        },job=>{
          if(state.preview?.preview_token!==preview.preview_token)return;
          if(preview.domain==='storage'&&preview.kind==='delete'&&job?.state==='failed'&&job.error?.code){
            publish({phase:'error',preview:null,error:errorSnapshot(job.error)});
          }else publish({phase:'error',error:{code:'preparation_failed'}});
        });
      }catch(error){fail(error);throw error;}
    },
    dismissPreview(){if(state.phase!=='committing')finishPreview('idle');},
    openPreview(job){const domain=job.result_ref?.kind==='snapshot_import_preview'?'snapshots':job.result_ref?.kind==='storage_import_preview'?'storage':null;if(!domain||job.state!=='succeeded')throw new ContractError('Job has no completed preview');publish({phase:'review',preview:reviewPreview(domain,'import',job.result_ref.preview),error:null});},
    async export(domain,body){
      if(state.exportState==='preparing')return;
      // A prior save receipt or cancellation must not describe the next file.
      publish({exportState:'preparing',exportFile:null,download:pendingDownload?state.download:null,error:null});
      try { const page=await write(`ui.${domain}.export`,body);if(!page){publish({exportState:'idle'});return;}
        watchJob(page.data,job=>{if(disposed)return;if(job.result_ref?.kind!=='download'){publish({exportState:'error'});fail(new ContractError('Export has no downloadable result'));return;}publish({exportState:'ready',exportFile:job.result_ref});},()=>publish({exportState:'error',error:{code:'preparation_failed'}}));
      } catch(error){publish({exportState:'error'});fail(error);throw error;}
    },
    download(descriptor){if(descriptor.expires_at<=now())return Promise.reject(Object.assign(new Error('Download expired'),{code:'download_expired'}));return runDownload(descriptor);},
    downloadRaw(options,filename){return runDownload({filename},options);},
    cancelDownload(){if(!downloadAbort)return;downloadAbort.abort();downloadEpoch++;downloadAbort=null;pendingDownload=null;publish({download:{...state.download,state:'cancelled'},error:null});},
    dispose(){disposed=true;upload?.dispose();downloadAbort?.abort();},
  });
}
