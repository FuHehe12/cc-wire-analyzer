// feature_ids: TOOL-03, NFR-08
import {freezeJson} from './json.mjs';
export function comparisonSelection(){return freezeJson({a:null,b:null,pending:null,part:'system',normalize:true,showRaw:false});}
export function comparisonCandidate(selection,candidate){
  if(!['step','prompt_snapshot'].includes(candidate.type)||typeof candidate.id!=='string'||!candidate.id)throw new TypeError('Comparison requires a fixed object');
  if([selection.a,selection.b].some(item=>item?.type===candidate.type&&item.id===candidate.id))return selection;
  if(!selection.a)return freezeJson({...selection,a:candidate,pending:null});
  if(!selection.b)return freezeJson({...selection,b:candidate,pending:null});
  return freezeJson({...selection,pending:candidate});
}
export function comparisonReplace(selection,side){if(!['a','b'].includes(side)||!selection.pending)throw new TypeError('Choose the comparison slot to replace');return freezeJson({...selection,[side]:selection.pending,pending:null});}
export function comparisonParams(selection){if(!selection.a||!selection.b)throw new TypeError('Select both comparison objects');const ref=item=>item.type==='prompt_snapshot'?`snapshot:${item.id}`:item.id;return {a:ref(selection.a),b:ref(selection.b),part:selection.part,normalize:selection.normalize};}
