// feature_ids: PRO-05, TOOL-03, NFR-08
// Formatting never mutates the text used for copying, hashing or model input.
export function formatContent(text,{json=false,invisible=false,complete=false}={}) {
  let shown=text,reason=null;
  if(json){if(!complete)reason='format_needs_complete';else try{shown=JSON.stringify(JSON.parse(text),null,2);}catch{reason='format_not_json';}}
  if(invisible)shown=shown.replace(/[\u0000-\u0009\u000b-\u001f\u007f\u00a0\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]/g,character=>`⟦U+${character.codePointAt(0).toString(16).toUpperCase().padStart(4,'0')}⟧`);
  return {text:shown,reason,transformed:shown!==text};
}
