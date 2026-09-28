// feature_ids: TOOL-02, TOOL-06, APP-02, NFR-07
import {freezeJson} from './json.mjs';
import {ContractError} from '../services/schema.mjs';
export function profileDraft(profile=null,{uuid=()=>crypto.randomUUID()}={}) {
  return {...(profile?Object.fromEntries(Object.entries(profile).filter(([key])=>key!=='configured')):{profile_id:uuid(),name:'',protocol:'messages',model:'',base_url:'',chunk_chars:4000,concurrency:1}),secret_action:'keep',secret:''};
}
export function profilesForSave(profiles,draft,{remove=false}={}) {
  const keep=profiles.filter(profile=>profile.profile_id!==draft.profile_id).map(profile=>{
    const value=profileDraft(profile);delete value.secret;return value;
  });
  if(!remove){const value={...draft};if(value.secret_action!=='replace')delete value.secret;keep.push(value);}
  return keep;
}
// Offsets use Unicode code points in the original text. The DOM here contains
// plain text only; no Markdown/HTML projection is accepted as a source range.
export function characterSelection(element,selection,sourceText) {
  if(!element||!selection||selection.isCollapsed||selection.rangeCount!==1)return null;
  const range=selection.getRangeAt(0);
  if(!element.contains(range.startContainer)||!element.contains(range.endContainer))return null;
  if(element.textContent!==sourceText)throw new ContractError('Displayed text differs from the original');
  const prefix=range.cloneRange();prefix.selectNodeContents(element);prefix.setEnd(range.startContainer,range.startOffset);
  const offset=[...prefix.toString()].length,length=[...range.toString()].length;
  if(length<1||[...sourceText].slice(offset,offset+length).join('')!==range.toString())throw new ContractError('Selection differs from original character range');
  return {offset_chars:offset,length_chars:length};
}
export function modelRequest(reader,{range=null,promptSnapshotId=null}={}) {
  const total=promptSnapshotId?reader.total:reader.totalChars,hash=promptSnapshotId?reader.part?.content_hash:reader.contentHash;
  if(!Number.isSafeInteger(total)||total<1||!/^[0-9a-f]{64}$/i.test(hash||''))throw new ContractError('Read this part before preparing model input');
  if(range&&(!Number.isSafeInteger(range.offset_chars)||!Number.isSafeInteger(range.length_chars)||range.offset_chars<0||range.length_chars<1||range.offset_chars+range.length_chars>total))throw new ContractError('Invalid selected character range');
  const ref=promptSnapshotId?{prompt_snapshot_id:promptSnapshotId,part_id:reader.part.part_id,field:reader.part.field}:{step_id:reader.ref.id,part_id:reader.part.part_id,field:reader.part.field};
  return freezeJson({part_ref:{...ref,text_sha256:hash,...(range||{})},characters:range?.length_chars??total,total,selected:Boolean(range)});
}
