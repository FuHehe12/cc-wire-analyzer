// feature_ids: TOOL-02, TOOL-03, NFR-08
import {continuation,textContinuation} from './query.mjs';
import {ContractError} from './schema.mjs';
import {createSha256} from '../core/sha256.mjs';
export async function readModelSource(api,contracts,origin,result,segment,signal) {
  const ref=result.source_ref||{},start=(ref.offset_chars||0)+segment.start,end=(ref.offset_chars||0)+segment.end;
  if(!ref.step_id&&!ref.prompt_snapshot_id){if(result.mode==='test')return null;throw new ContractError('Model result has no recorded source reference');}
  if(end<start||end-start>1024*1024)throw new ContractError('Model source segment exceeds reading budget');
  let operation,path,snapshot=null;
  if(ref.step_id){operation='steps.part';path={id:ref.step_id,part:ref.part_id};}
  else {
    let options={path:{id:ref.prompt_snapshot_id},params:{limit:100,max_bytes:262144}},part=null,pages=0,seen=new Set();
    do {const page=await api.read('snapshots.get',{...options,signal});if(page.data.snapshot.prompt_snapshot_id!==ref.prompt_snapshot_id)throw new ContractError('Model source snapshot changed');
      if(snapshot&&snapshot!==page.snapshot_id)throw new ContractError('Model source directory changed');snapshot=page.snapshot_id;
      part=page.data.sections.find(item=>item.part_id===ref.part_id&&(!ref.field||item.field===ref.field));if(part)break;
      const next=page.next.page;if(!next)break;if(seen.has(next)||++pages>64)throw new ContractError('Model source directory exceeds budget');seen.add(next);options=continuation(contracts,'snapshots.get',next,origin);
    }while(true);
    if(!part||part.content_hash!==result.source_hash)throw new ContractError('Model source hash changed or section is missing');
    operation='snapshots.part';path={id:ref.prompt_snapshot_id,part:part.section_id};snapshot=null;
  }
  let text='',offset=start,asOf=null,next=null;
  do {signal.throwIfAborted();const options=next?continuation(contracts,operation,next,origin):{path,params:{...(operation==='steps.part'?{field:ref.field}:{}),offset_chars:offset,length_chars:Math.max(1,Math.min(65536,end-offset))}};
    if(options.path.id!==path.id||options.path.part!==path.part)throw new ContractError('Model source continuation changed object');
    const page=await api.read(operation,{...options,signal});
    if(asOf&&page.as_of!==asOf)throw new ContractError('Model source time changed');asOf=page.as_of;
    if(snapshot&&page.snapshot_id!==snapshot)throw new ContractError('Model source snapshot changed');snapshot=page.snapshot_id;
    const data=page.data,chars=[...data.text].length,used=Math.min(chars,end-offset);
    if(data.offset_chars!==offset||end>data.total_chars||(offset<end&&!chars)||operation==='steps.part'&&(data.part_id!==ref.part_id||data.field!==ref.field||data.content_hash!==result.source_hash))throw new ContractError('Model source range or hash changed');
    text+=[...data.text].slice(0,used).join('');offset+=used;next=textContinuation(page);
    if(offset<end&&!next)throw new ContractError('Model source ended early');
  }while(offset<end);
  const hash=createSha256();hash.update(new TextEncoder().encode(text));if(hash.digest()!==segment.input_hash)throw new ContractError('Model source differs from the submitted segment');
  return {text,start,end};
}
