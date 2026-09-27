// feature_ids: PRO-05, SEQ-05, NFR-08
import {ui} from '../i18n/workspace.mjs';
export function partLabel(part,language,position=0) {
  const role=['user','assistant','system','developer','tool'].includes(part.role)?ui(`role_${part.role}`,language):null;
  const direction=['request','response'].includes(part.direction)?ui(part.direction,language):null;
  const index=Number.isSafeInteger(part.message_index)?`#${part.message_index+1}`:`#${position+1}`;
  const group=['instructions','parameters','tools','metadata'].includes(part.group)?ui(`group_${part.group}`,language):null;
  const kind=['text','reasoning','thinking','parameter','tool_use','tool_call','tool_result','tool_definition','media'].includes(part.kind)?ui(`kind_${part.kind}`,language):part.kind;
  const ordinal=Number.isSafeInteger(part.ordinal)?`${ui('block',language)} ${part.ordinal+1}`:part.field;
  const identity=[group||role||direction,index,part.name||kind,part.name?part.field:ordinal].filter(Boolean).join(' · ');
  return {identity,preview:part.preview||'',size:part.unicode_chars===null?`${part.utf8_bytes} B`:`${part.unicode_chars} ${ui('characters',language)}`};
}
export function preferredPart(parts,pane='preview') {
  const text=part=>['text','thinking','reasoning','tool_use','tool_call','tool_result'].includes(part.kind)&&!['model','temperature','max_tokens','top_p'].includes(part.field);
  return parts.find(part=>part.is_new_input===true&&text(part)) ||
    (pane==='response'?parts.find(part=>part.direction==='response'&&part.kind==='text'):parts.findLast(part=>part.role==='user'&&text(part))) ||
    parts.find(part=>part.direction==='response'&&text(part)) || parts.find(text) || parts[0];
}
export function visibleParts(parts,query,language) {
  const needle=query.toLocaleLowerCase(language).trim();
  return parts.map((part,index)=>({part,index,label:partLabel(part,language,index)})).filter(item=>!needle||`${item.label.identity} ${item.label.preview} ${item.part.part_id}`.toLocaleLowerCase(language).includes(needle));
}
