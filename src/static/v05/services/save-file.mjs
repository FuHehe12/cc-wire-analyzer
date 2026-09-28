// feature_ids: REC-07, TOOL-03, APP-02, NFR-07
import {ContractError} from './schema.mjs';
export const BROWSER_SAVE_LIMIT=8*1024*1024;
const bridgeMethods=['save_begin','save_write','save_commit','save_abort'];
export function saveMode(host=globalThis) {
  if(bridgeMethods.every(key=>typeof host.pywebview?.api?.[key]==='function'))return 'native';
  return typeof host.showSaveFilePicker==='function'?'stream':'bounded';
}
function base64(bytes,host) {
  let text='';for(let offset=0;offset<bytes.length;offset+=16384)text+=String.fromCharCode(...bytes.subarray(offset,offset+16384));
  return host.btoa(text);
}
// Call from the user click, before network waits, to preserve picker activation.
export async function chooseFileSink(filename,{host=globalThis,size=null,signal}={}) {
  signal?.throwIfAborted();
  const mode=saveMode(host);
  if(mode==='native'){
    const api=host.pywebview.api,choice=await api.save_begin({filename});if(choice===null)return null;
    if(typeof choice?.sink_id!=='string'||!choice.sink_id)throw new ContractError('Invalid native save destination');
    if(signal?.aborted){await api.save_abort({sink_id:choice.sink_id});signal.throwIfAborted();}
    let offset=0;
    return {async write(bytes){if(!(bytes instanceof Uint8Array)||bytes.length>1048576)throw new ContractError('Invalid native save chunk');if(!bytes.length)return;const result=await api.save_write({sink_id:choice.sink_id,offset,bytes_base64:base64(bytes,host)});offset+=bytes.length;if(result?.offset!==offset)throw new ContractError('Native save acknowledgement changed');},async close(result){if(result.size!==offset)throw new ContractError('Native save size changed');const saved=await api.save_commit({sink_id:choice.sink_id,...result});if(saved?.saved!==true)throw new ContractError('Native save was not committed');},async abort(){await api.save_abort({sink_id:choice.sink_id});}};
  }
  if(mode==='stream'){
    const handle=await host.showSaveFilePicker({suggestedName:filename});signal?.throwIfAborted();
    const writer=await handle.createWritable();
    if(signal?.aborted){await writer.abort();signal.throwIfAborted();}
    return {write:bytes=>writer.write(bytes),close:()=>writer.close(),abort:()=>writer.abort()};
  }
  if(size===null||size>BROWSER_SAVE_LIMIT)throw Object.assign(new Error('Choose native streaming save for this file'),{code:'streaming_save_required'});
  const chunks=[];let received=0;
  return {async write(bytes){received+=bytes.byteLength;if(received>BROWSER_SAVE_LIMIT||received>size)throw new ContractError('Browser save budget exceeded');chunks.push(bytes);},async close(result){if(result.size!==size||received!==size)throw new ContractError('Incomplete browser save');const url=host.URL.createObjectURL(new Blob(chunks,{type:'application/octet-stream'}));const link=host.document.createElement('a');link.href=url;link.download=filename;link.click();host.setTimeout(()=>host.URL.revokeObjectURL(url),1000);chunks.length=0;},async abort(){chunks.length=0;}};
}
