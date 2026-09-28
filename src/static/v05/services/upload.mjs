// feature_ids: REC-07, TOOL-03, NFR-07
import {freezeJson} from '../core/json.mjs';
import {ContractError} from './schema.mjs';
const bodies=new WeakMap();
export async function createUploadIntent(contracts,{bytes,start,total,uploadId=null,filename=''},{uuid=()=>crypto.randomUUID()}={}) {
  const operation=contracts.get('ui.upload');
  if(operation.spec.request_media_type!=='application/octet-stream')throw new ContractError('Upload transport is not registered');
  if(!(bytes instanceof Uint8Array)||bytes.byteLength<1||bytes.byteLength>1048576||!Number.isSafeInteger(start)||!Number.isSafeInteger(total)||start<0||start+bytes.byteLength>total)throw new ContractError('Invalid upload byte range');
  const copy=bytes.slice(),key=uuid();
  if(!/^[0-9a-f-]{36}$/i.test(key))throw new ContractError('Invalid upload idempotency key');
  const checksum=[...new Uint8Array(await crypto.subtle.digest('SHA-256',copy))].map(value=>value.toString(16).padStart(2,'0')).join('');
  const metadata=operation.input({content_range:`bytes ${start}-${start+copy.byteLength-1}/${total}`,chunk_sha256:checksum,filename,...(uploadId?{upload_id:uploadId}:{})});
  const intent=freezeJson({operationId:'ui.upload',path:{},params:{},body:metadata,idempotencyKey:key});bodies.set(intent,copy);return intent;
}
export function uploadBody(intent) {const bytes=bodies.get(intent);if(!bytes)throw new ContractError('Expected an immutable upload intent');return bytes.slice();}
export function createUploadSession({api,contracts,file,onChange=()=>{},chunkBytes=1048576,uuid}) {
  if(!Number.isSafeInteger(file?.size)||file.size<1||typeof file.slice!=='function'||typeof file.name!=='string'||!Number.isSafeInteger(chunkBytes)||chunkBytes<1||chunkBytes>1048576)throw new ContractError('Choose a nonempty local file');
  let state=freezeJson({state:'ready',filename:file.name,total:file.size,received:0,uploadId:null,error:null}),pending=null,abort=null,intent=null,disposed=false;
  const publish=patch=>{if(disposed)return;state=freezeJson({...state,...patch});onChange(state);};
  return Object.freeze({snapshot:()=>state,
    resume(){
      if(disposed)return Promise.reject(new ContractError('Upload session is disposed'));
      if(pending)return pending;if(state.state==='complete')return Promise.resolve(state);
      abort=new AbortController();publish({state:'uploading',error:null});
      pending=(async()=>{
        while(state.received<file.size){
          abort.signal.throwIfAborted();
          if(!intent){const bytes=new Uint8Array(await file.slice(state.received,Math.min(file.size,state.received+chunkBytes)).arrayBuffer());intent=await createUploadIntent(contracts,{bytes,start:state.received,total:file.size,uploadId:state.uploadId,filename:file.name},{uuid});}
          abort.signal.throwIfAborted();
          const page=await api.upload(intent,{signal:abort.signal}),result=page.data;
          const expected=Math.min(file.size,state.received+chunkBytes);
          if(result.upload_id!==(state.uploadId||intent.idempotencyKey)||result.size!==file.size||result.received_bytes!==expected||result.state!==(expected===file.size?'ready':'partial'))throw new ContractError('Upload acknowledgement differs from submitted range');
          intent=null;publish({received:result.received_bytes,uploadId:result.upload_id,state:result.state==='ready'?'complete':'uploading'});
        }
        return state;
      })().catch(error=>{publish({state:error.code==='outcome_unknown'?'outcome_unknown':abort.signal.aborted?'paused':'error',error:{code:error.code||error.name}});throw error;}).finally(()=>{pending=null;});return pending;
    },
    pause(){abort?.abort();},
    dispose(){disposed=true;abort?.abort();intent=null;},
  });
}
