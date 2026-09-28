// feature_ids: APP-02, TOOL-03, NFR-07
// Page confirmation owns no write. The caller keeps its reviewed object/revision.
import {freezeJson} from '../core/json.mjs';
export function createReview({onChange=()=>{}}={}){
  let current=null,resolve=null;
  const publish=value=>{current=value?freezeJson(value):null;onChange(current);};
  function finish(value){const pending=resolve;resolve=null;publish(null);pending?.(value);}
  return Object.freeze({snapshot:()=>current,
    ask(message,{prompt=false,maxLength=256}={}){if(resolve)throw new Error('Another confirmation is already open');return new Promise(done=>{resolve=done;publish({message,prompt,maxLength,value:'',invalid:false});});},
    edit(value){if(current?.prompt)publish({...current,value,invalid:false});},
    accept(){if(!current)return;const value=current.prompt?current.value.trim():true;if(current.prompt&&(!value||[...value].length>current.maxLength)){publish({...current,invalid:true});return;}finish(value);},
    dismiss(){finish(current?.prompt?null:false);},dispose(){finish(null);},
  });
}
