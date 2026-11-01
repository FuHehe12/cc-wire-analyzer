// feature_ids: TOOL-01, TOOL-03, TOOL-04, TOOL-05, TOOL-07, NFR-11
// Analysis page actions (queries, branches, comparison sections, tool details). Moved out of app.mjs
// so that file stays under 500 lines (issue 261013_界面复查与重新设计); behaviour is unchanged.
import {createAnalysisController,analysisOperations,analysisItems} from './analysis.mjs';
import {continuation} from './query.mjs';
import {comparisonParams} from '../core/compare.mjs';
export function createAnalysisActions({state,getApi,watchJob,fail,scheduleRender,withinBudget,available,resetScroll}){
  function controller(key,operation=analysisOperations[key]) {
    if(!state.analysisControllers[key])state.analysisControllers[key]=createAnalysisController({api:getApi(),contracts:state.contracts,operation,origin:location.origin,watchJob,
      onError:fail,checkBudget:next=>withinBudget({analysis:{...state.analysis,[key]:next}}),onChange:next=>{state.analysis[key]=next;scheduleRender();}});
    return state.analysisControllers[key];
  }
  async function run(key) {
    if(!available(analysisOperations[key]))return;
    if(key==='compare'){if(!state.comparison.a||!state.comparison.b||state.comparison.pending)return;clearComparison();return controller('compare').run({scope:{source:'all'},params:comparisonParams(state.comparison)});}
    const draft=state.analysisDrafts[key]||{};let params={...draft};
    if(['timing','changes'].includes(key))params={fields:key};
    if(key==='search'){if(!draft.q.trim())return;params={q:draft.q.trim(),match:draft.match,...(draft.zone==='all_zones'?{}:{zone:[draft.zone]})};}
    if(key==='unknowns'&&!draft.category)params={};
    if(key==='tools'){if(!draft.tool.trim())delete params.tool;else params.tool=draft.tool.trim();for(const child of ['tool-detail','tool-result']){state.analysisControllers[child]?.clear();delete state.analysis[child];}}
    state.analysisBranch=null;state.analysisControllers.branch?.dispose();delete state.analysisControllers.branch;delete state.analysis.branch;
    resetScroll.add(`analysis-${key}`);await controller(key).run({scope:state.scope,params});
  }
  async function branch(operation,link,key,{params=null,label=null}={}) {
    const model=state.analysis[key];if(!model)return;
    state.analysisControllers.branch?.dispose();delete state.analysisControllers.branch;delete state.analysis.branch;
    const options=continuation(state.contracts,operation,link,location.origin);state.analysisBranch={operation,label,sourceKey:key,path:options.path,params:options.params};
    await controller('branch',operation).run(params?{scope:model.scope,path:options.path,params:{...options.params,...params},expectedSnapshot:model.snapshotId}:{scope:model.scope,link,expectedSnapshot:model.snapshotId});
  }
  function clearComparison(){for(const key of ['compare','compare-a','compare-b','compare-a-text','compare-b-text']){state.analysisControllers[key]?.dispose();delete state.analysisControllers[key];delete state.analysis[key];}state.compareParts={};}
  async function compareSections(side){
    const parent=state.analysis.compare,link=parent?.pages[0]?.data.section_links[side];if(!link)return;
    await controller('compare-'+side,'compare.get').run({scope:parent.scope,link,expectedSnapshot:parent.snapshotId});
  }
  async function comparePart(side,index){
    const section=analysisItems(state.analysis['compare-'+side])[index];if(!section)return;
    let operation=null;for(const candidate of ['steps.part','snapshots.part']){if(!state.contracts.has(candidate))continue;try{continuation(state.contracts,candidate,section.read_link,location.origin);operation=candidate;break;}catch{}}
    if(!operation)throw new Error('Unregistered comparison source link');
    const key=`compare-${side}-text`;state.analysisControllers[key]?.dispose();delete state.analysisControllers[key];delete state.analysis[key];state.compareParts[side]=section;resetScroll.add(`compare-${side}-original`);
    await controller(key,operation).run({link:section.read_link,expectedSnapshot:operation==='steps.part'?state.analysis.compare.snapshotId:null});
  }
  async function openTool(id) {
    const parent=state.analysis.tools;if(!parent?.snapshotId||!available('tools.get'))return;
    state.analysisControllers['tool-result']?.clear();delete state.analysis['tool-result'];
    await controller('tool-detail','tools.get').run({scope:parent.scope,path:{id},params:{snapshot_id:parent.snapshotId},expectedSnapshot:parent.snapshotId});
  }
  async function openToolResult(occurrence) {
    const parent=state.analysis['tool-detail'],call=parent?.pages[0]?.data.call;if(!call||!available('tools.result'))return;
    await controller('tool-result','tools.result').run({scope:parent.scope,path:{id:call.tool_call_id},params:{occurrence_id:occurrence,snapshot_id:parent.snapshotId,length_chars:65536},expectedSnapshot:parent.snapshotId});
  }
  return {controller,run,branch,clearComparison,compareSections,comparePart,openTool,openToolResult};
}
