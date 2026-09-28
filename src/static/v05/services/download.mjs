// feature_ids: REC-07, TOOL-03, NFR-07
import {createSha256} from '../core/sha256.mjs';
import {ContractError} from './schema.mjs';
// The sink must stage writes and commit only on close (File System Access and
// the native desktop file bridge use this protocol). Failure calls abort.
export async function downloadTo(api,descriptor,sink,{signal,onProgress=()=>{},yieldFrame=()=>new Promise(resolve=>setTimeout(resolve,0))}={}) {
  if(!descriptor||!Number.isSafeInteger(descriptor.size)||descriptor.size<0||!/^[0-9a-f]{64}$/.test(descriptor.sha256)||typeof descriptor.download_id!=='string'||!['write','close','abort'].every(key=>typeof sink?.[key]==='function'))throw new ContractError('Invalid immutable download descriptor or file sink');
  const digest=createSha256();let start=0,etag;
  try{
    while(start<descriptor.size){
      signal?.throwIfAborted();const end=Math.min(descriptor.size,start+1048576);
      const page=await api.readRaw('ui.downloads.get',{path:{id:descriptor.download_id},range:{start,end},...(etag?{expectedETag:etag}:{}),signal});
      if(page.range.total!==descriptor.size)throw new ContractError('Download size changed');etag=page.etag;digest.update(page.bytes);await sink.write(page.bytes);start=end;onProgress({received:start,total:descriptor.size});await yieldFrame();
    }
    signal?.throwIfAborted();if(digest.digest()!==descriptor.sha256)throw new ContractError('Download checksum did not match');const result={size:start,sha256:descriptor.sha256};await sink.close(result);return result;
  }catch(error){try{await sink.abort();}catch{error.cleanupFailed=true;}throw error;}
}

export async function rawTo(api,options,sink,{signal,onProgress=()=>{},first=null,yieldFrame=()=>new Promise(resolve=>setTimeout(resolve,0))}={}) {
  const digest=createSha256();let size=0;
  try {
    let page=first||await api.readRaw('steps.raw',{...options,signal});
    // A running or interrupted exchange has no authoritative complete length.
    // Never rename its observed prefix as a complete original message.
    if(page.captureState!=='complete'||page.range.start!==0)throw Object.assign(new Error('Original capture is incomplete'),{code:'raw_incomplete'});
    const total=page.range.total===null&&page.range.end===0?0:page.range.total,etag=page.etag;
    if(!Number.isSafeInteger(total)||total<0)throw new ContractError('Original length is unknown');
    while(true){
      signal?.throwIfAborted();
      if(page.range.start!==size||page.range.end>total||(size>0&&page.range.total!==total)||page.etag!==etag||page.captureState!=='complete')throw new ContractError('Original range changed during download');
      digest.update(page.bytes);await sink.write(page.bytes);size=page.range.end;onProgress({received:size,total});
      if(size===total)break;
      if(!page.bytes.length)throw new ContractError('Original range made no progress');
      await yieldFrame();page=await api.readRaw('steps.raw',{...options,signal,range:{start:size,end:Math.min(total,size+1048576)},expectedETag:etag});
    }
    signal?.throwIfAborted();const result={size,sha256:digest.digest()};await sink.close(result);return result;
  }catch(error){try{await sink.abort();}catch{error.cleanupFailed=true;}throw error;}
}
