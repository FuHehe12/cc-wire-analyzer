// feature_ids: APP-02
// The top bar has four groups (issue 261013_界面复查与重新设计). Analysis and setup each hold several
// sub-views; the group button reopens the sub-view the user last visited in that group.
const analysisOperations={tools:'tools.list',search:'search.list',stats:'stats.get',timing:'steps.list',changes:'steps.list',errors:'errors.list',unknowns:'unknowns.list',instructions:'instructions.list',compare:'compare.get',snapshots:'snapshots.list'};
export const setupViews=['connect','data','jobs','settings'];
export const navGroups=['requests','sessions','analysis','setup'];
export function analysisTabs(contracts){return Object.keys(analysisOperations).filter(view=>contracts.has(analysisOperations[view]));}
export function navGroup(view){
  if(view==='requests'||view==='sessions')return view;
  if(Object.hasOwn(analysisOperations,view))return 'analysis';
  return 'setup'; // settings, connect, data, jobs and the job result page opened from jobs
}
export function groupEntry(group,{contracts,lastView={}}){
  if(group==='analysis'){const tabs=analysisTabs(contracts);return tabs.includes(lastView.analysis)?lastView.analysis:tabs[0]||'requests';}
  if(group==='setup')return setupViews.includes(lastView.setup)?lastView.setup:'connect';
  return group;
}
