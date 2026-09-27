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
    signal?.throwIfAborted();if(digest.digest()!==descriptor.sha256)throw new ContractError('Download checksum did not match');await sink.close();return {size:start,sha256:descriptor.sha256};
  }catch(error){await sink.abort();throw error;}
}
