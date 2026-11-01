// feature_ids: APP-02, SEQ-05
export const columnLabels={annotation:'star',started_at:'time',status:'state',client:'client',protocol:'protocol',provider:'provider',model:'model',upstream:'upstream_actual',kind:'kind',duration:'duration',usage:'tokens',changes:'changes',preview:'preview'};
// Matches the backend default (settings.py); the other columns stay available in Settings.
const defaults=['annotation','started_at','status','model','duration','usage','preview'];
export function currentDisplay(state){return state.display||state.settings?.display||null;}
export function requestColumns(state){const saved=currentDisplay(state)?.columns.requests;return saved?[...saved.order.filter(key=>saved.visible.includes(key)),...['upstream','changes'].filter(key=>!saved.order.includes(key))]:defaults;}
export function editDisplay(state,field,value,key) {
  const source=currentDisplay(state);if(!source)return false;
  const next=structuredClone(source),columns=next.columns.requests;
  if(field==='visible') {if(!columns.order.includes(key))return false;const selected=new Set(columns.visible);value?selected.add(key):selected.delete(key);if(!selected.size)return false;columns.visible=columns.order.filter(name=>selected.has(name));}
  else if(field==='width'){if(!columns.order.includes(key)||!Number.isInteger(value)||value<48||value>1200)return false;columns.widths[key]=value;}
  else if(field==='move'){const from=columns.order.indexOf(key),to=from+value;if(from<0||to<0||to>=columns.order.length)return false;[columns.order[from],columns.order[to]]=[columns.order[to],columns.order[from]];}
  else if(field==='list_fraction'){if(!Number.isFinite(value)||value<.2||value>.7)return false;next.layout.list_fraction=value;}
  else if(field==='part_tree_width'){if(!Number.isInteger(value)||value<144||value>400)return false;next.layout.part_tree_width=value;}
  else return false;
  state.display=next;state.preferenceDirty=true;return true;
}
export function workspacePreferences(state,timezone) {
  const old=state.settings?.workspace||{ranges_by_source:{}},ranges={...old.ranges_by_source};
  if(state.scope.since&&state.scope.until)ranges[state.scope.source]={since:state.scope.since,until:state.scope.until,timezone};
  return {last_source:state.scope.source,last_view:state.view==='sessions'?'sessions':'requests',ranges_by_source:Object.fromEntries(Object.entries(ranges).slice(-256))};
}
export function preferenceChanges(state,timezone){return {appearance:state.appearance,language:state.language,scale:state.scale,display:{...currentDisplay(state),density:state.density,text_size:state.bodySize},workspace:workspacePreferences(state,timezone)};}
export function restoreWorkspace(state,localDate) {
  const saved=state.settings?.workspace;if(!saved)return;
  state.filters.source=saved.last_source;state.scope.source=saved.last_source;state.view=saved.last_view==='requests'?'requests':'sessions';
  const range=saved.ranges_by_source[saved.last_source];if(range){state.filters.since=localDate(new Date(range.since));state.filters.until=localDate(new Date(range.until));Object.assign(state.scope,{since:range.since,until:range.until});}
}
