// feature_ids: APP-02, PRO-05, SEQ-05, CON-02, NFR-07, NFR-08
import {applyDisplay,displayMirror,createPreferenceSaver,observeSystemAppearance} from './services/preferences.mjs';
import {shouldFollow} from './core/follow.mjs';
import {createUiNavigation,navigationAction} from './services/ui-navigation.mjs';
import {workspaceKey} from './render/keyboard.mjs';
import {stopRecording} from './services/recording-stop.mjs';
import {appendSessionPage,sessionSnapshot,readGraphBatch} from './services/session-pages.mjs';
import {stopService} from './services/service-stop.mjs';
import {completeAnalysisText} from './services/analysis-copy.mjs';
import {currentDisplay,editDisplay,restoreWorkspace} from './core/display.mjs';
import {readPrepared} from './services/prepared-query.mjs';
import {locateStep} from './services/session-location.mjs';
import {createAnnotationsController} from './services/annotations.mjs';
import {createConnectionsController} from './services/connections.mjs';
import {loadCompleteText} from './services/full-copy.mjs';
import {selectContentPart} from './services/reader-navigation.mjs';
import {createReview} from './services/review.mjs';
import {installEditing} from './render/editing.mjs';
import {installSplitResize} from './render/split-resize.mjs';
import {toggleFacetValue,clearAllFilters,removeFilterEntry} from './core/filter-chips.mjs';
import {layoutGraphs} from './render/graph-layout.mjs';
import {recordingLabel,recordingWarning} from './views/runtime.mjs';
import {loadContracts, loadUiBootstrap} from './services/bootstrap.mjs';
import {createApiClient, createWriteIntent} from './services/http.mjs';
import {createCache} from './services/cache.mjs';
import {createDetailsController} from './services/details.mjs';
import {openPanorama} from './services/panorama.mjs';
import {createReadChannel, continuation} from './services/query.mjs';
import {createPoller} from './services/polling.mjs';
import {createJobWatcher} from './services/job-watch.mjs';
import {workspaceRouteView,parseHash, serializeRoute} from './core/router.mjs';
import {navGroup,groupEntry} from './core/navigation-groups.mjs';
import {presetRange} from './core/range-presets.mjs';
import {stableJson} from './core/json.mjs';
import {byteLength} from './core/json.mjs';
import {errorPresentation} from './services/errors.mjs';
import {renderWorkspace, escapeText, recordingOwners, refreshRetentionEdit} from './views/workspace.mjs';
import {ui} from './i18n/workspace.mjs';
import {preferredPart} from './views/parts.mjs';
import {inlineId} from './services/inline-reader.mjs';
import {createSnapshotsController} from './services/snapshots.mjs';
import {installUnsavedFlag,snapshotDraftDirty,hasUnsavedChanges} from './core/drafts.mjs';
import {createManagementController} from './services/management.mjs';
import {createModelResultsController} from './services/model-results.mjs';
import {storageSelection} from './views/management.mjs';
import {profileDraft,profilesForSave,characterSelection,modelRequest} from './core/model-input.mjs';
import {createUpdatesController} from './services/updates.mjs';
import {createRetentionController} from './services/retention.mjs';
import {createDiscoveryController,discoveryItems,recordedDayRange,readRetainedRange} from './services/discovery.mjs';
import {createClientsController} from './services/clients.mjs';
import {comparisonSelection,comparisonCandidate,comparisonReplace} from './core/compare.mjs';
import {analysisOperations,analysisItems} from './services/analysis.mjs';
import {createAnalysisActions} from './services/analysis-actions.mjs';
const root=document.getElementById('app');
let disposeEditing=null,disposeSplitResize=null,navigation=null,preferenceSaver=null,disposeSystemAppearance=null;
let disposed=false, api, polling, jobWatcher, copyAbort=null, renderBusy=false, selectionEpoch=0;
const actionsInFlight=new Map(), uncertainWrites=new Map();
const timezone=Intl.DateTimeFormat().resolvedOptions().timeZone;
const channels={jobs:createReadChannel(),list:createReadChannel(),sessions:createReadChannel(),conversation:createReadChannel(),graph:createReadChannel(),storage:createReadChannel(),usage:createReadChannel()};
const list=()=>({status:'idle',pages:[],next:null});
const localDate=date=>new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,23);
const today=new Date(); today.setHours(0,0,0,0); const tomorrow=new Date(today);tomorrow.setDate(tomorrow.getDate()+1);
const state={modelResults:null,modelResultsController:null,modelDraft:null,modelDirty:false,modelReview:null,management:null,managementController:null,usage:null,usageStatus:'idle',storage:null,storageStatus:'idle',storageSource:null,storageDates:[],view:'requests',full:false,language:'zh',appearance:'system',scale:100,authorized:false,controllerId:null,contracts:null,cache:createCache({structuredBytes:8*1024*1024}),controllers:{},readers:{},tableScroll:0,tableHeight:600,
  runtime:null,list:list(),sessions:list(),conversation:null,conversationStatus:'idle',conversationTarget:null,graph:null,snapshots:null,snapshotController:null,snapshotQuery:'',snapshotDraft:null,selected:null,sessionSearch:'',sessionQuery:'',partSearch:{},openTurns:[],lines:[],jobs:[],error:null,notice:null,copying:null,
  filters:{source:'local',since:localDate(today),until:localDate(tomorrow),client:[],model:[],protocol:[],provider:[],kind:[],status:[],tool:'',star:'',session:'',exclude_session:'',client_session_id:''},scope:{source:'local'},settings:null,density:'standard',bodySize:16,preferenceDirty:false,settingsSaved:false,upstreamDraft:''};
Object.assign(state,{splitMode:'vertical',retention:null,retentionController:null,discovery:null,discoveryController:null,discoverySource:null,filterPanelOpen:false,lastView:{},customRange:false,rangePreset:null,clients:null,clientsController:null,nativeDirectory:false,comparison:comparisonSelection(),compareParts:{},analysis:{},analysisControllers:{},analysisBranch:null,analysisDrafts:{search:{q:'',match:'literal',zone:'all_zones'},stats:{group_by:['model']},unknowns:{category:''},tools:{tool:'',group_by:'none'}}});
try{if(globalThis.localStorage?.getItem('ccwa_v05_split_mode')==='side')state.splitMode='side';}catch{}
installUnsavedFlag(globalThis,()=>state);
let savedScroll={}, rerenderPending=false;
const reviewController=createReview({onChange:review=>{state.review=review;scheduleRender();}});
async function askReview(message,options){const active=document.activeElement,target={id:active?.id,action:active?.dataset?.action,value:active?.dataset?.value};const result=reviewController.ask(message,options);render();document.getElementById(options?.prompt?'action-review-value':'action-review-cancel')?.focus();const value=await result;render();(target.id?document.getElementById(target.id):[...root.querySelectorAll('[data-action]')].find(node=>node.dataset.action===target.action&&node.dataset.value===target.value))?.focus();return value;}
const resetScroll=new Set();
function applyAppearance() {
  document.documentElement.lang=state.language;
  document.documentElement.dataset.theme=state.appearance==='system'?(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'):state.appearance;
  document.documentElement.style.zoom=String(state.scale/100);
  const layout=currentDisplay(state)?.layout;if(layout){document.documentElement.style.setProperty('--list-track',`${layout.list_fraction}fr`);document.documentElement.style.setProperty('--reader-track',`${1-layout.list_fraction}fr`);document.documentElement.style.setProperty('--directory-width',`${layout.part_tree_width}px`);}
  document.documentElement.style.setProperty('--body-size',`${state.bodySize}px`);
  document.documentElement.style.setProperty('--row-height',`${{compact:30,standard:36,comfortable:42}[state.density]}px`);
}
function render() {
  if(disposed||!state.contracts)return;
  renderBusy=true;if(state.error&&state.errorObject)presentFailure(state.errorObject);
  const positions=Object.fromEntries([...root.querySelectorAll('[data-scroll]')].map(el=>[el.dataset.scroll,{top:el.scrollTop,left:el.scrollLeft}]));
  if(!state.full)savedScroll={...savedScroll,...positions};
  const active=document.activeElement;const focus=active?.id;const selection=(active instanceof HTMLInputElement||active instanceof HTMLTextAreaElement)?{start:active.selectionStart,end:active.selectionEnd}:null;
  const disclosures=new Map([...root.querySelectorAll('details[data-preserve-open]')].map(el=>[el.dataset.preserveOpen,el.open]));
  root.innerHTML=renderWorkspace(state);root.setAttribute('aria-busy','false');applyAppearance();layoutGraphs(root);
  for(const el of root.querySelectorAll('details[data-preserve-open]'))if(disclosures.has(el.dataset.preserveOpen))el.open=disclosures.get(el.dataset.preserveOpen);
  for(const el of root.querySelectorAll('[data-scroll]')) {const key=el.dataset.scroll,pos=resetScroll.has(key)?{top:0,left:0}:positions[key]||savedScroll[key];if(pos){el.scrollTop=pos.top;el.scrollLeft=pos.left;if(resetScroll.has(key))savedScroll[key]=pos;}}
  resetScroll.clear();
  if(focus){const el=document.getElementById(focus);el?.focus({preventScroll:true});if(selection&&(el instanceof HTMLTextAreaElement||(el instanceof HTMLInputElement&&['text','search','url'].includes(el.type))))el.setSelectionRange(selection.start,selection.end);}
  renderBusy=false;
}
function scheduleRender(){if(!rerenderPending){rerenderPending=true;queueMicrotask(()=>{rerenderPending=false;render();});}}
function announce(message){state.notice=message;document.getElementById('announcer').textContent=message;scheduleRender();}
function presentFailure(error){const details=errorPresentation(error,{language:state.language,errorCatalog:state.contracts.guide.errors,actionCatalog:state.contracts.guide.actions,fallback:ui(error.code==='cache_budget'?'range_limit':error.code==='empty_range'?'empty_range':'failed',state.language)});state.recovery=details.recovery;state.error=[details.title,details.reason,details.code,details.requestId].filter(Boolean).join(' · ');}
function fail(error){state.errorObject=error;presentFailure(error);scheduleRender();}
function available(operation){if(!state.contracts.has(operation)){announce(ui('unavailable',state.language));return false;}return true;}
function withinBudget(next) {const values={list:state.list.pages,sessions:state.sessions.pages,conversation:state.conversation,graph:state.graph?.pages||[],snapshots:state.snapshots,analysis:state.analysis,...next};if(byteLength(values)>16*1024*1024){const error=new Error(ui('range_limit',state.language));error.code='cache_budget';throw error;}}
function scopeFromInputs(){
  const fields=state.filters,value={source:fields.source};if(Boolean(fields.since)!==Boolean(fields.until))throw new Error('Both range boundaries are required');
  if(fields.since){value.since=new Date(fields.since).toISOString();value.until=new Date(fields.until).toISOString();if(Date.parse(value.since)>=Date.parse(value.until))throw new Error('The end must follow the start');}
  for(const key of ['client','model','protocol','provider','kind','status']){const selected=(Array.isArray(fields[key])?fields[key]:fields[key].split(',')).map(item=>item.trim()).filter(Boolean);if(selected.length)value[key]=selected;}
  for(const key of ['tool','session','exclude_session','client_session_id'])if(fields[key].trim())value[key]=fields[key].trim();if(fields.star)value.star=fields.star==='true';return value;
}
async function applyScope(){const scope=scopeFromInputs();Object.values(channels).forEach(channel=>channel.cancel());state.scope=scope;preferenceSaver?.save();state.discoveryController.baseline(null);state.discoveryController.facets(scope).catch(fail);state.graph=null;state.openTurns=[];state.conversationStatus='idle';state.conversationTarget=null;state.list=list();state.sessions=list();state.conversation=null;for(const controller of Object.values(state.analysisControllers))controller.clear();state.analysisBranch=null;if(Object.hasOwn(analysisOperations,state.view))await runAnalysis(state.view);else await loadList(state.view==='sessions'?'sessions':'list');}
function refreshDates(){if(disposed)return;const source=state.filters.source,id=source==='all'?null:source==='local'?discoveryItems(state.discovery,'sources').find(item=>item.local)?.source_id||null:source;if(state.discoverySource!==id){state.discoverySource=id;state.discoveryController.dates(id).catch(fail);}}

async function loadList(kind='list',append=false,resume=null) {
  const operation=kind==='list'?'steps.list':'sessions.list';if(!available(operation))return;
  const previous=state[kind];if(append&&previous.status==='loading')return;
  const options=resume|| (append?continuation(state.contracts,operation,previous.next,location.origin):{params:{...state.scope,limit:50,max_bytes:262144,...(kind==='list'?{fields:'summary'}:{...(state.sessionQuery?{q:state.sessionQuery}:{}),order:'recent_input'})}});
  const ticket=channels[kind].begin(JSON.stringify(state.scope));previous.status='loading';state.error=null;render();
  await channels[kind].settle(ticket,signal=>api.read(operation,{...options,signal}),page=>{
    if(page.data.job){previous.status='preparing';watchJob(page.data.job,()=>{if(channels[kind].matches(ticket))return loadList(kind,append,continuation(state.contracts,operation,page.next.page,location.origin));},()=>{if(channels[kind].matches(ticket)){previous.status='error';scheduleRender();}});scheduleRender();return;}
    if(append&&previous.pages.length&&(page.snapshot_id!==previous.pages[0].snapshot_id||page.as_of!==previous.pages[0].as_of))throw new Error('Snapshot changed');
    const pages=append?[...previous.pages,page]:[page];withinBudget({[kind]:pages});state[kind]={status:page.coverage.complete?'ready':'partial',pages,next:page.next.page};if(kind==='list'&&!append)state.discoveryController?.baseline(page.snapshot_id);if(!append){resetScroll.add(kind==='list'?'requests':'session-list');if(kind==='list')state.tableScroll=0;}scheduleRender();
    // The server scans in short batches; keep reading until a screenful instead of showing two rows and a button.
    if(page.next.page&&page.coverage.reasons?.includes('scan_pending')&&pages.length<20&&pages.reduce((n,item)=>n+item.data.items.length,0)<50)queueMicrotask(()=>{if(channels[kind].matches(ticket))loadList(kind,true).catch(fail);});
  },error=>{previous.status='error';fail(error);});
}
async function selectStep(ref,{full=false,snapshotId=null,fresh=false}={}) {
  if(state.annotation?.id!==ref.id){if(state.annotation?.dirty&&!await askReview(ui('discard_note',state.language)))return;state.annotationController?.clear();}
  const epoch=++selectionEpoch;
  if(full&&!state.full)savedScroll={...savedScroll,...Object.fromEntries([...root.querySelectorAll('[data-scroll]')].map(el=>[el.dataset.scroll,{top:el.scrollTop,left:el.scrollLeft}]))};
  copyAbort?.abort();state.selected=ref;state.full=full;state.error=null;
  if(full){render();await openPanorama({controllers:state.controllers,cache:state.cache,ref,snapshotId,fresh,current:()=>epoch===selectionEpoch,selectFirst});}
  else {render();await state.controllers.preview.open(ref,{snapshotId});if(epoch===selectionEpoch)await selectFirst('preview');}
}
async function selectFirst(pane){const reader=state.controllers[pane].snapshot();const part=preferredPart(state.cache.get(reader.outlineKey)?.data.parts||[],pane);if(part)await state.controllers[pane].select(part.part_id,part.field);await state.controllers[pane].readDefault();}
async function locateConversation() {
  const reader=state.readers.preview,outline=state.cache.get(reader?.outlineKey),step=outline?.data.step;
  if(!step?.session_id)return;
  if(!state.locateOrigin)state.locateOrigin={view:state.view,full:state.full,selected:state.selected,conversation:state.conversation,conversationTarget:state.conversationTarget,graph:state.graph,openTurns:state.openTurns,readers:{...state.readers},scroll:{...savedScroll,...Object.fromEntries([...root.querySelectorAll('[data-scroll]')].map(el=>[el.dataset.scroll,{top:el.scrollTop,left:el.scrollLeft}]))}};
  state.full=false;state.view='sessions';render();
  const result=await locateStep(step,{current:()=>state,openSession:(id,source,append=false)=>openSession(id,source,append,null,{autoGraph:false}),loadGraph});
  if(result.state==='interrupted')return;if(result.state!=='located')announce(ui(result.state==='step_unknown'?'locate_step_unknown':'locate_turn_unknown',state.language));
  render();const turn=[...root.querySelectorAll('[data-turn]')].find(node=>node.dataset.turn===step.turn_id);turn?.scrollIntoView({block:'nearest'});const node=[...root.querySelectorAll('[data-graph-step]')].find(node=>node.dataset.graphStep===step.step_id);node?.focus({preventScroll:true});
}
async function openSession(id,source,append=false,resume=null,{autoGraph=true}={}) {
  if(!available('sessions.get'))return;
  if(!append&&!resume){channels.graph.cancel();state.graph=null;state.conversation=null;state.openTurns=[];resetScroll.add('conversation');resetScroll.add('graph');}
  state.conversationTarget=id;state.conversationStatus='loading';scheduleRender();
  const directory=!append&&!resume&&sessionSnapshot(state,id,source);
  const scope=directory?{snapshot_id:directory}:{...state.scope,source};
  const options=resume||(append?continuation(state.contracts,'sessions.get',state.conversation.next.page,location.origin):{path:{id},params:{...scope,limit:50,max_bytes:262144}});
  const ticket=channels.conversation.begin(id);
  await channels.conversation.settle(ticket,signal=>readPrepared({api,contracts:state.contracts,operation:'sessions.get',options,origin:location.origin,signal,watchJob,onPreparing:()=>{state.conversationStatus='preparing';scheduleRender();}}),page=>{
    if(append){const combined=appendSessionPage(state.conversation,page);withinBudget({conversation:combined});state.conversation=combined;}
    else {withinBudget({conversation:page});state.conversation={...page,fromDirectory:directory===page.snapshot_id};state.openTurns=page.data.turns.slice(0,1).map(turn=>turn.turn_id);}state.conversationStatus='ready';scheduleRender();
    if(!append&&autoGraph&&state.contracts?.has('sessions.timeline')&&channels.conversation.matches(ticket))loadGraph(null).catch(fail);
  },error=>{state.conversationStatus='error';fail(error);});
}
async function loadGraph(turnId=null,append=false) {
  if(!available('sessions.timeline')||!state.conversation)return;
  const session=state.conversation.data.session,operation='sessions.timeline';
  if(!append){state.graph={turnId,pages:[],next:null,status:'loading'};resetScroll.add('graph');}
  const graph=state.graph;graph.status='loading';
  const params={snapshot_id:state.conversation.snapshot_id,limit:100,max_bytes:524288,...(turnId&&state.contracts.get(operation).spec.params_schema.properties.turn_id?{turn_id:turnId}:{})};
  const ticket=channels.graph.begin(session.session_id);scheduleRender();
  await channels.graph.settle(ticket,signal=>readGraphBatch({root:session.session_id,snapshotId:params.snapshot_id,graph,
    includeChildren:state.conversation.fromDirectory,excludeSession:state.scope.exclude_session,read:(id,link)=>{
      const options=link?continuation(state.contracts,operation,link,location.origin):{path:{id},params};
      if(options.path.id!==id)throw new Error('Session changed');
      return readPrepared({api,contracts:state.contracts,operation,options,origin:location.origin,signal,watchJob,onPreparing:()=>{graph.status='preparing';scheduleRender();}});
    }}),({pages,next})=>{
    withinBudget({graph:pages});state.graph={...graph,pages,next,status:'ready'};scheduleRender();
  },error=>{graph.status='error';fail(error);});
}
async function copyPart(pane,full) {
  copyAbort?.abort();const controller=new AbortController();copyAbort=controller;
  const reader=state.controllers[pane],original=reader.snapshot();
  state.copying=pane;scheduleRender();
  try {
  const text=full?await loadCompleteText(reader,'step',{signal:controller.signal}):reader.loadedText();controller.signal.throwIfAborted();
  try {await navigator.clipboard.writeText(text);announce(ui('copied',state.language)+(full?' · '+[...text].length+' '+ui('characters',state.language):''));}catch{announce(ui('copy_failed',state.language));}
  } finally {if(copyAbort===controller){state.copying=null;scheduleRender();}}
}
async function write(operation,body,path={}) {
  if(!state.authorized){announce(ui('desktop_needed',state.language));return null;}if(!available(operation))return null;
  const key=stableJson({operation,body,path});
  if(actionsInFlight.has(key))return actionsInFlight.get(key);
  const intent=uncertainWrites.get(key)||createWriteIntent(state.contracts,operation,{body,path});
  const pending=api.write(intent).then(page=>{uncertainWrites.delete(key);return page;},error=>{error.operationId=operation;if(error.code==='outcome_unknown')uncertainWrites.set(key,intent);throw error;}).finally(()=>actionsInFlight.delete(key));
  actionsInFlight.set(key,pending);return pending;
}
function watchJob(job,finished=()=>{},failed=()=>{}) {
  jobWatcher.watch(job,finished,failed);
}
const {controller:analysisController,run:runAnalysis,branch:analysisBranch,clearComparison:clearComparisonResults,compareSections,comparePart,openTool,openToolResult}=createAnalysisActions({state,getApi:()=>api,watchJob:(...args)=>watchJob(...args),fail:error=>fail(error),scheduleRender:()=>scheduleRender(),withinBudget:next=>withinBudget(next),available:operation=>available(operation),resetScroll});
async function analysisSource(id,key,part=null) {
  const model=state.analysis[key];if(!model?.snapshotId)return;
  const page=await api.read('steps.get',{path:{id},params:{snapshot_id:model.snapshotId}});
  if(page.snapshot_id!==model.snapshotId||page.data.step.step_id!==id)throw new Error('Source identity changed');
  await selectStep({id,source_id:page.data.step.source_id,type:'step'},{full:true,snapshotId:model.snapshotId});
  if(part)await selectContentPart(state.controllers,state.cache,{stepId:id,partId:part.id,field:part.field,snapshotId:model.snapshotId});
}
async function loadSystem(){if(!state.authorized||!available('ui.system.info'))return;state.systemStatus='loading';render();try{state.system=await api.read('ui.system.info');state.systemStatus='ready';}catch(error){state.systemStatus='error';throw error;}finally{scheduleRender();}}
async function refreshRuntime(){const page=await api.read('runtime.get');state.runtime=page.data;scheduleRender();return page.data;}
async function navigate(view,jobId=null) {
  channels.jobs.cancel();state.inspectedJobId=view==='jobs'&&jobId&&available('jobs.get')?jobId:null;
  if(['analysis','setup'].includes(view))view=groupEntry(view,state);const group=navGroup(view);if(group==='analysis'||group==='setup')state.lastView={...state.lastView,[group]:view};copyAbort?.abort();state.full=false;state.view=view;state.error=null;if(['requests','sessions'].includes(view))preferenceSaver?.save();render();
  if(view==='settings'){state.retentionController.sync(state.settings);state.connectionsController.sync();state.connectionsController.load().catch(fail);if(state.authorized)await Promise.all([state.updatesController.load(),loadSystem()]);}
  if(view==='connect'){await Promise.all([state.contracts.has('clients.list')?state.clientsController.load():null,state.connectionsController.load()]);}
  if(view==='requests'&&!state.list.pages.length)await loadList();
  if(view==='sessions'&&!state.sessions.pages.length)await loadList('sessions');
  if(Object.hasOwn(analysisOperations,view)&&!state.analysis[view]?.pages.length&&!['search','compare'].includes(view))await runAnalysis(view);
  if(view==='snapshots'&&available('snapshots.list'))await state.snapshotController.list({q:state.snapshotQuery});
  if(view==='data'&&state.authorized)await Promise.all([loadManagement('storage'),loadManagement('usage')]);
  if(view==='jobs'&&state.inspectedJobId)return jobWatcher.inspect(state.inspectedJobId,channels.jobs);
  if(view==='jobs'&&state.authorized&&available('ui.jobs.list'))await channels.jobs.settle(channels.jobs.begin('list'),signal=>api.read('ui.jobs.list',{signal}),page=>{state.jobs=page.data;scheduleRender();},fail);
}
async function loadManagement(kind,append=false) {
  const operation=kind==='storage'?'ui.storage.catalog':'ui.usage.get';if(!state.authorized||!available(operation))return;
  const options=append?continuation(state.contracts,operation,state.storage.next.page,location.origin):{params:{limit:100}};
  const ticket=channels[kind].begin(kind);state[kind+'Status']='loading';scheduleRender();
  await channels[kind].settle(ticket,signal=>api.read(operation,{...options,signal}),page=>{
    if(kind==='storage'){if(append&&(page.snapshot_id!==state.storage.snapshot_id||page.as_of!==state.storage.as_of))throw new Error('Storage catalog changed');if(append)page={...page,data:{...page.data,sources:[...new Map([...state.storage.data.sources,...page.data.sources].map(source=>[source.source_id,source])).values()],days:[...state.storage.data.days,...page.data.days]}};else state.storageDates=[];if(!page.data.sources.some(source=>source.source_id===state.storageSource))state.storageSource=page.data.sources[0]?.source_id||null;}
    if(byteLength(page)>4*1024*1024)throw new Error('Management view budget reached');state[kind]=page;state[kind+'Status']='ready';scheduleRender();
  },error=>{state[kind+'Status']='error';fail(error);});
}
async function saveModel(remove=false) {
  if(!state.settings||!state.modelDraft)return;
  const draft=state.modelDraft,submitted=stableJson(draft);const page=await write('ui.config.save',{expected_revision:state.settings.revision,changes:{model_profiles:profilesForSave(state.settings.model_profiles,draft,{remove})}});
  if(page){state.settings=page.data;if(stableJson(state.modelDraft)===submitted){state.modelDraft=remove?null:profileDraft(page.data.model_profiles.find(profile=>profile.profile_id===draft.profile_id));state.modelDirty=false;}announce(ui('saved',state.language));}
}
async function snapshotChanged(page){state.snapshotController.invalidateList();announce(ui('snapshot_saved',state.language)+' · '+page.data.name);if(state.view==='snapshots')await state.snapshotController.list({q:state.snapshotQuery});}
async function saveSnapshot() {
  const saved=state.snapshots.detail?.data.snapshot,draft=state.snapshotDraft;
  if(!draft||draft.id!==saved?.prompt_snapshot_id)return;
  const submitted=stableJson(draft),id=draft.id,section=state.snapshots.part?.section_id;
  const page=await write('ui.snapshots.update',{expected_revision:saved.revision,name:draft.name,note:draft.note,tags:draft.tags.split(',').map(value=>value.trim()).filter(Boolean)},{id});
  if(!page)return;announce(ui('saved',state.language));if(state.snapshotDraft?.id!==id)return;
  await state.snapshotController.open(id);const detail=state.snapshots.detail?.data;
  if(state.snapshotDraft?.id!==id||detail?.snapshot.prompt_snapshot_id!==id)return;
  if(stableJson(state.snapshotDraft)===submitted)state.snapshotDraft={id,name:detail.snapshot.name,note:detail.snapshot.note,tags:detail.snapshot.tags.join(', ')};
  const part=detail.sections.find(item=>item.section_id===section)||detail.sections[0];if(part)await state.snapshotController.select(part.section_id);scheduleRender();
}
function openModelReview(mode,pane,inlineIndex=null) {
  const profile=state.settings?.model_profiles[0];if(!profile){announce(ui('configure_model',state.language));navigate('settings');return;}
  let input;
  if(inlineIndex!==null){const controller=state.controllers[pane],detail=controller.snapshot(),part=state.cache.get(detail.outlineKey)?.data.parts[inlineIndex],item=part&&detail.inlineParts?.[inlineId(part)];if(!part||!item)return;const text=controller.inlineText(part),range=characterSelection(root.querySelector(`[data-inline-pane="${pane}:${inlineIndex}"]`),window.getSelection(),text);input=modelRequest({ref:detail.ref,part,totalChars:item.totalChars,contentHash:item.contentHash},{range});}
  else{const reader=pane==='snapshot'?state.snapshotController:state.controllers[pane],snapshot=reader.snapshot(),text=pane==='snapshot'?reader.text():reader.loadedText();const range=characterSelection(root.querySelector(`[data-reader-pane="${pane}"]`),window.getSelection(),text);input=modelRequest(snapshot,{range,...(pane==='snapshot'?{promptSnapshotId:state.snapshots.detail.data.snapshot.prompt_snapshot_id}:{})});}
  const spec=state.contracts.get(`ui.${mode}`).spec.input_schema.properties;const promptChoices=spec.prompt_profile?.enum||[];
  state.modelReview={mode,input,profile_id:profile.profile_id,chunk_chars:profile.chunk_chars,target_language:state.settings.translation.target_language,promptChoices,prompt_profile:promptChoices[0],submitting:false};render();document.getElementById('review-profile')?.focus();
}
async function submitModelReview() {
  const review=state.modelReview;if(!review||review.submitting)return;review.submitting=true;render();
  try{const body=review.mode==='test'?review.body:{part_ref:review.input.part_ref,profile_id:review.profile_id,chunk_chars:review.chunk_chars,...(review.mode==='translate'?{target_language:review.target_language}:{prompt_profile:review.prompt_profile})};const page=await write(review.mode==='test'?'ui.model.test':`ui.${review.mode}`,body);if(page){if(state.modelReview===review)state.modelReview=null;watchJob(page.data,()=>{});await navigate('jobs');}}catch(error){review.error=state.contracts.guide.errors.find(item=>item.code===error.code)?.messages?.[state.language]||error.code||ui('failed',state.language);throw error;}finally{review.submitting=false;scheduleRender();}
}
async function action(name,value,element) {
  if(name==='analysis-copy-full'){copyAbort?.abort();const abort=new AbortController();copyAbort=abort;state.copying=value;render();try{const text=await completeAnalysisText(state.analysisControllers[value],{signal:abort.signal});abort.signal.throwIfAborted();await navigator.clipboard.writeText(text);announce(ui('copied',state.language)+' · '+[...text].length+' '+ui('characters',state.language));}finally{if(copyAbort===abort){state.copying=null;render();}}return;}
  if(name==='follow-new'){state.followNew=!state.followNew;render();if(shouldFollow(state,{selection:globalThis.getSelection()?.toString()}))return loadList();return;}
  if(name==='history-back'||name==='history-forward')return navigation?.[name==='history-back'?'back':'forward']();
  if(name==='service-stop'){const page=await stopService({readRuntime:refreshRuntime,review:runtime=>askReview(ui('service_stop_confirm',state.language)+'\n\n'+runtime.instance_id),write});if(page){state.serviceDraining=true;polling.dispose();announce(ui('service_draining',state.language));}return;}
  if(name==='preferences-retry')return preferenceSaver?.save();
  if(name==='preferences-restore'){if(preferenceSaver?.restore())loadList(state.view==='sessions'?'sessions':'list').catch(fail);return;}
  if(name==='column-move'){editDisplay(state,'move',Number(element.dataset.offset),value);preferenceSaver?.save();render();return;}
  if(name==='view')return navigate(value);
  if(name==='recover'&&state.recovery){const {kind,params}=state.recovery,handledError=state.error,view={open_settings:'settings',open_client_setup:'connect',open_storage:'data',inspect_job:'jobs',review_outcome:'jobs'}[kind];state.recovery=null;if(view)return navigate(view,kind==='inspect_job'?params.job_id:null);if(kind==='refresh_state'){await refreshRuntime();if(state.error===handledError)state.error=null;render();return;}if(['restart_query','retry_later'].includes(kind))return action('refresh','',element);if(kind==='adjust_range'){document.getElementById('since')?.focus();return;}if(kind==='split_input')return navigate('settings');}
  if(name==='annotation-open')return state.annotationController.open(state.selected.id);
  if(name==='annotation-close')return state.annotationController.hide();
  if(name==='special-part'){const options=continuation(state.contracts,'steps.part',value,location.origin);return selectContentPart(state.controllers,state.cache,{stepId:options.path.id,partId:options.path.part,field:options.params.field,snapshotId:options.params.snapshot_id});}
  if(name==='connections-refresh')return state.connectionsController.load();
  if(name==='connection-start')return state.connectionsController.start(value);
  if(name==='connection-release'){
    await state.connectionsController.release(value);
    if(state.clients?.interrupted?.length)await state.clientsController.loadInterrupted();
    return;
  }
  if(name==='recording-discard')return state.connectionsController.discard();
  if(name==='system-refresh')return Promise.all([refreshRuntime(),loadSystem()]);
  if(name==='locate-conversation')return locateConversation();
  if(name==='locate-return'&&state.locateOrigin){channels.conversation.cancel();channels.graph.cancel();const origin=state.locateOrigin;state.locateOrigin=null;Object.assign(state,{view:origin.view,full:origin.full,selected:origin.selected,conversation:origin.conversation,conversationTarget:origin.conversationTarget,graph:origin.graph,openTurns:origin.openTurns});for(const pane of ['preview','request','response'])if(origin.readers[pane]?.ref&&!state.controllers[pane].restore(origin.readers[pane]))await state.controllers[pane].open(origin.readers[pane].ref,{direction:pane==='preview'?null:pane});savedScroll=origin.scroll;resetScroll.clear();render();for(const el of root.querySelectorAll('[data-scroll]')){const pos=origin.scroll[el.dataset.scroll];if(pos){el.scrollTop=pos.top;el.scrollLeft=pos.left;}}return;}
  if(name==='graph-window'&&state.graph){state.graph.windowStart=Number(value);resetScroll.add('graph');render();return;}
  if(name==='analysis-run')return runAnalysis(value);
  if(name==='retention-reload')return state.retentionController.reload();
  if(name.startsWith('update-')){const method={check:'check',download:'download',review:'review',apply:'apply',dismiss:'dismiss',cancel:'cancel',refresh:'load',releases:'releases',acknowledge:'acknowledge','recovery-review':'reviewRecovery'}[name.slice(7)];if(method)return state.updatesController[method]();}
  if(name==='action-review-dismiss'){reviewController.dismiss();render();return;}
  if(name==='retention-confirm')return state.retentionController.confirm();
  if(name==='retention-dismiss')return state.retentionController.dismiss();
  if(name==='discovery-more')return state.discoveryController.more(value);
  if(name==='discovery-cancel')return state.discoveryController.cancel(value);
  if(name==='new-count-retry')return state.discoveryController.count({retry:true});
  if(name==='facet-clear'){state.filters[value]=value==='tool'?'':[];render();return;}
  if(name==='facet-toggle'){const field=element.dataset.field;if(field){state.filters[field]=toggleFacetValue(state.filters,field,value);render();}return;}
  if(name==='filters-clear-all'){state.filters=clearAllFilters(state.filters);render();return;}
  if(name==='filter-chip-remove'){const field=element.dataset.field;if(field){state.filters=removeFilterEntry(state.filters,field,value);return navigation?navigation.perform(applyScope):applyScope();}return;}
  if(name==='split-orientation'){state.splitMode=state.splitMode==='side'?'vertical':'side';try{globalThis.localStorage?.setItem('ccwa_v05_split_mode',state.splitMode);}catch{}render();return;}
  if(name==='quick-start-recording'){const first=state.lines?.find(line=>!line.capture_enabled)||state.lines?.[0];return first?state.connectionsController.start(first.line_id):navigate('connect');}
  if(name==='scope-preset'){
    if(value==='custom'){state.customRange=true;render();document.getElementById('since')?.focus();return;}
    const source=state.filters.source,range=value==='all'?await readRetainedRange({source,api,contracts:state.contracts,origin:location.origin,signal:new AbortController().signal,watchJob}):presetRange(value);
    if(!range||state.filters.source!==source)return;
    const since=new Date(range.since),until=new Date(range.until);state.customRange=false;state.rangePreset={name:value,since:since.toISOString(),until:until.toISOString()};
    state.filters.since=localDate(since);state.filters.until=localDate(until);return navigation.perform(applyScope);
  }
  if(name==='scope-day'){const range=recordedDayRange(discoveryItems(state.discovery,'dates')[Number(value)]);if(range){state.filters.source=range.source;state.filters.since=localDate(new Date(range.since));state.filters.until=localDate(new Date(range.until));state.customRange=true;state.filterPanelOpen=false;return navigation.perform(applyScope);}return;}
  if(name==='clients-refresh')return state.clientsController.load();
  if(name.startsWith('client-')){const controller=state.clientsController;const method={'client-new':'edit','client-edit':'edit','client-remove':'requestRemove','client-remove-confirm':'remove','client-discard':'discard','client-discard-confirm':'confirmDiscard','client-review-cancel':'dismiss','client-directory':'chooseDirectory','client-health':'health','client-history':'history','client-prepare':'prepare','client-start':'start','client-restore-review':'reviewRestore','client-restore-confirm':'restore','client-cleanup-review':'reviewCleanup','client-cleanup-confirm':'cleanup'}[name];if(method)return controller[method](value||null);}
  if(name==='compare-add'){
    let candidate;if(value==='snapshot'){const item=state.snapshots.detail?.data.snapshot;if(!item)return;candidate={type:'prompt_snapshot',id:item.prompt_snapshot_id,label:item.name,source:item.source_id||'snapshots'};}
    else{const pane=value.split(':')[1],detail=state.readers[pane];if(!detail?.ref)return;const step=state.cache.get(state.controllers.preview.snapshot().outlineKey)?.data.step;candidate={type:'step',id:detail.ref.id,source:detail.ref.source_id,label:step?.preview||detail.ref.id};}
    const selected=comparisonCandidate(state.comparison,candidate);if(selected!==state.comparison){state.comparison=selected;if(!selected.pending)clearComparisonResults();}return navigate('compare');
  }
  if(name==='compare-remove'){state.comparison={...state.comparison,[value]:null};clearComparisonResults();render();return;}
  if(name==='compare-replace'){state.comparison=comparisonReplace(state.comparison,value);clearComparisonResults();render();return;}
  if(name==='compare-dismiss'){state.comparison={...state.comparison,pending:null};render();return;}
  if(name==='compare-sections')return compareSections(value);
  if(name==='compare-part'){const [side,index]=value.split(':');return comparePart(side,Number(index));}
  if(name==='compare-copy'){await navigator.clipboard.writeText(state.analysis[`compare-${value}-text`].pages.map(page=>page.data.text).join(''));announce(ui('copied',state.language));return;}
  if(name==='tool-open')return openTool(value);
  if(name==='tool-result')return openToolResult(value);
  if(name==='tool-copy'){await navigator.clipboard.writeText(state.analysis['tool-result'].pages.map(page=>page.data.content.text||'').join(''));announce(ui('copied',state.language));return;}
  if(name==='analysis-more')return state.analysisControllers[value]?.more();
  if(name==='analysis-retry')return state.analysisControllers[value]?.retry();
  if(name==='analysis-cancel')return state.analysisControllers[value]?.cancel();
  if(name==='analysis-close'){state.analysisControllers.branch?.dispose();delete state.analysisControllers.branch;delete state.analysis.branch;state.analysisBranch=null;render();return;}
  if(name==='analysis-branch')return analysisBranch(analysisOperations[element.dataset.queryKey],value,element.dataset.queryKey,{label:ui('group_details',state.language)});
  if(name==='analysis-part')return analysisBranch('steps.part',value,element.dataset.queryKey,{label:ui('raw_excerpt',state.language)});
  if(name==='analysis-step')return analysisSource(value,element.dataset.queryKey);
  if(name==='analysis-copy'){await navigator.clipboard.writeText(state.analysis.branch.pages.map(page=>page.data.text||'').join(''));announce(ui('copied',state.language));return;}
  if(name==='analysis-source-part'){const info=state.analysisBranch;return analysisSource(info.path.id,'branch',{id:info.path.part,field:info.params.field});}
  if(name==='search-hit'){const hit=analysisItems(state.analysis.search)[Number(value)];if(hit)return analysisBranch('steps.part',hit.read_link,'search',{params:{offset_chars:Math.max(0,hit.start_char-256),length_chars:4096},label:`${ui('source_position',state.language)} ${hit.start_char}–${hit.end_char}`});return;}
  if(name==='model-new'||name==='model-edit'){if(state.modelDirty&&!await askReview(ui('discard_model',state.language)))return;const profile=name==='model-edit'?state.settings?.model_profiles.find(item=>item.profile_id===value):null;state.modelDraft=profileDraft(profile);state.modelDirty=false;render();return;}
  if(name==='model-discard'){if(state.modelDirty&&!await askReview(ui('discard_model',state.language)))return;state.modelDraft=null;state.modelDirty=false;render();return;}
  if(name==='model-remove'){if(await askReview(ui('remove_model',state.language)))return saveModel(true);return;}
  if(name==='model-test'){if(!state.modelDraft)return;const fields=state.contracts.get('ui.model.test').spec.input_schema.properties.draft_override.properties;const draft=Object.fromEntries(Object.entries(state.modelDraft).filter(([key])=>Object.hasOwn(fields,key)));if(draft.secret_action!=='replace')delete draft.secret;state.modelReview={mode:'test',model:draft.model,base_url:draft.base_url,body:{profile_id:state.modelDraft.profile_id,draft_override:draft},submitting:false};render();root.querySelector('[data-action="model-review-close"]')?.focus();return;}
  if(name==='model-result-open'){state.view='model-result';state.full=false;render();await state.modelResultsController.open(value);const first=state.modelResults?.data?.segments.find(segment=>segment.read_link&&segment.state!=='split');if(first)await state.modelResultsController.select(first.part_no);return;}
  if(name==='model-result-refresh')return state.modelResultsController.open(state.modelResults.jobId);
  if(name==='model-result-select')return state.modelResultsController.select(Number(value));
  if(name==='model-result-more')return state.modelResultsController.open(state.modelResults.jobId,{append:true});
  if(name==='model-result-part-more')return state.modelResultsController.more();
  if(name==='model-result-cancel')return state.modelResultsController.cancel();
  if(name==='model-result-copy-full'||name==='snapshot-copy-full'){copyAbort?.abort();const abort=new AbortController();copyAbort=abort;const snapshot=name==='snapshot-copy-full';state.copying=snapshot?'snapshot':'model-result';render();try{const text=await loadCompleteText(snapshot?state.snapshotController:state.modelResultsController,snapshot?'snapshot':'model',{signal:abort.signal});abort.signal.throwIfAborted();await navigator.clipboard.writeText(text);announce(ui('copied',state.language)+' · '+[...text].length+' '+ui('characters',state.language));}finally{if(copyAbort===abort){state.copying=null;render();}}return;}
  if(name==='model-result-copy'){await navigator.clipboard.writeText(state.modelResultsController.text());announce(ui('copied',state.language));return;}
  if(name==='model-review'){const [mode,pane]=value.split(':');return openModelReview(mode,pane);}
  if(name==='inline-model-review'){const [mode,pane,index]=value.split(':');return openModelReview(mode,pane,Number(index));}
  if(name==='inline-snapshot-part'){const [pane,index]=value.split(':'),reader=state.controllers[pane].snapshot(),part=state.cache.get(reader.outlineKey)?.data.parts[Number(index)];if(!part)return;const name_=await askReview(ui('snapshot_name',state.language),{prompt:true});if(name_===null)return;const page=await write('ui.snapshots.create',{step_id:reader.ref.id,parts:[{part_id:part.part_id,field:part.field}],name:name_,note:'',tags:[]});if(page)await snapshotChanged(page);return;}
  if(name==='model-review-close'){state.modelReview=null;render();return;}
  if(name==='usage-refresh')return loadManagement('usage');
  if(name==='storage-refresh')return loadManagement('storage');
  if(name==='storage-more')return loadManagement('storage',true);
  if(name==='storage-rebuild'){const selected=storageSelection(state);if(selected)return state.managementController.rebuild(selected);return;}
  if(name==='storage-export'||name==='storage-delete'){const selected=storageSelection(state);if(selected)return name==='storage-export'?state.managementController.export('storage',selected):state.managementController.previewDelete('storage',selected);return;}
  if(name==='upload-pause')return state.managementController.pauseUpload();
  if(name==='upload-resume')return state.managementController.resumeUpload();
  if(name==='download-cancel')return state.managementController.cancelDownload();
  if(name==='export-save'&&state.management.exportFile)return state.managementController.download(state.management.exportFile);
  if(name==='management-confirm')return state.managementController.confirmPreview(value);
  if(name==='management-dismiss')return state.managementController.dismissPreview();
  if(name==='job-download'){const job=state.jobs.find(item=>item.job_id===value);if(job?.state==='succeeded')return state.managementController.download(job.result_ref);return;}
  if(name==='job-preview'){const job=state.jobs.find(item=>item.job_id===value);if(job)return state.managementController.openPreview(job);return;}
  if(name==='snapshot-clear-selection'){state.snapshotSelection=[];render();return;}
  if(name==='snapshot-export-batch'||name==='snapshot-delete-batch'){const ids=state.snapshotSelection||[];if(ids.length)return name==='snapshot-export-batch'?state.managementController.export('snapshots',{ids}):state.managementController.previewDelete('snapshots',{ids});return;}
  if(name==='snapshot-instructions'){const reader=state.controllers[value],ref=reader.snapshot().ref;while(reader.snapshot().outlineNext){const before=reader.snapshot();if(before.outlineStatus==='loading')throw Object.assign(new Error('Directory is still loading'),{code:'busy'});await reader.moreOutline();const after=reader.snapshot();if(after.error||after.outlineStatus==='cancelled'||after.ref.id!==ref.id)return;if(after.outlineNext===before.outlineNext)throw new Error('Directory did not progress');}const parts=state.cache.get(reader.snapshot().outlineKey).data.parts.filter(part=>['instructions','tools'].includes(part.group)).map(({part_id,field})=>({part_id,field}));if(!parts.length){announce(ui('no_parts',state.language));return;}const name=await askReview(ui('snapshot_name',state.language),{prompt:true});if(name===null)return;const page=await write('ui.snapshots.create',{step_id:ref.id,parts,name,note:'',tags:[]});if(page)await snapshotChanged(page);return;}
  if(name==='snapshot-export')return state.managementController.export('snapshots',{ids:[value]});
  if(name==='refresh'){if(state.full)return selectStep(state.selected,{full:true,fresh:true});return Object.hasOwn(analysisOperations,state.view)?runAnalysis(state.view):loadList(state.view==='sessions'?'sessions':'list');}
  if(name==='list-more')return loadList('list',true);
  if(name==='load-session-directory')return loadList('sessions');
  if(name==='sessions-more')return loadList('sessions',true);
  if(name==='full')return selectStep(state.selected,{full:true});
  if(name==='back'){state.full=false;render();return;}
  if(name==='reader-mode'){state.readerDisplay||={};state.readerDisplay[value]||={};state.readerDisplay[value].directory=!state.readerDisplay[value].directory;render();return;}
  if(name==='inline-read'||name==='inline-more'){const [pane,index]=value.split(':');const controller=state.controllers[pane],reader=controller.snapshot(),part=state.cache.get(reader.outlineKey)?.data.parts[Number(index)];if(part)await controller.readInline(part,name==='inline-more');return;}
  if(name==='inline-copy'){const [pane,index]=value.split(':');const controller=state.controllers[pane],reader=controller.snapshot(),part=state.cache.get(reader.outlineKey)?.data.parts[Number(index)];if(part){const text=controller.inlineText(part);try{await navigator.clipboard.writeText(text);announce(ui('copied',state.language));}catch{announce(ui('copy_failed',state.language));}}return;}
  if(name==='part'){copyAbort?.abort();const [pane,index]=value.split(':');const reader=state.controllers[pane].snapshot();const part=state.cache.get(reader.outlineKey)?.data.parts[Number(index)];state.readerDisplay||={};state.readerDisplay[pane]||={};state.readerDisplay[pane].directory=true;if(part)await state.controllers[pane].select(part.part_id,part.field);return;}
  if(name==='reader-format'||name==='reader-invisible'){state.readerDisplay||={};state.readerDisplay[value]||={};const key=name==='reader-format'?'json':'invisible';state.readerDisplay[value][key]=!state.readerDisplay[value][key];render();return;}
  if(name==='directory-more')return state.controllers[value].moreOutline();
  if(name==='directory-cancel')return state.controllers[value].cancelOutline();
  if(name==='part-more')return state.controllers[value].more();
  if(name==='copy'||name==='copy-full')return copyPart(value,name==='copy-full');
  if(name==='star'){
    const row=state.list.pages.flatMap(page=>page.data.items).find(item=>item.step_id===value);if(!row)return;
    const page=await write('ui.annotation.save',{expected_revision:row.annotation.revision,star:!row.annotation.star},{id:value});if(page)announce(ui('star_saved',state.language));return;
  }
  if(name==='snapshot-part'){
    const reader=state.controllers[value].snapshot();if(!reader.part)return;
    const name=await askReview(ui('snapshot_name',state.language),{prompt:true});if(name===null)return;
    const page=await write('ui.snapshots.create',{step_id:reader.ref.id,parts:[{part_id:reader.part.part_id,field:reader.part.field}],name,note:'',tags:[]});if(page)await snapshotChanged(page);return;
  }
  if(name==='copy-cancel'){copyAbort?.abort();state.copying=null;render();return;}
  if(name==='snapshot-open'){
    if(state.snapshotDraft?.id===value&&snapshotDraftDirty(state))return;
    if(state.snapshotDraft?.id!==value&&snapshotDraftDirty(state)&&!await askReview(ui('discard_draft',state.language)))return;
    await state.snapshotController.open(value);const detail=state.snapshots.detail?.data;if(detail?.snapshot.prompt_snapshot_id!==value)return;state.snapshotDraft={id:value,name:detail.snapshot.name,note:detail.snapshot.note,tags:detail.snapshot.tags.join(', ')};
    if(detail.sections[0])await state.snapshotController.select(detail.sections[0].section_id);scheduleRender();return;
  }
  if(name==='snapshot-section')return state.snapshotController.select(value);
  if(name==='snapshot-list-more')return state.snapshotController.list({q:state.snapshotQuery,append:true});
  if(name==='snapshot-sections-more')return state.snapshotController.open(state.snapshots.detail.data.snapshot.prompt_snapshot_id,{append:true});
  if(name==='snapshot-part-more')return state.snapshotController.more();
  if(name==='snapshot-copy'){await navigator.clipboard.writeText(state.snapshotController.text());announce(ui('copied',state.language));return;}
  if(name==='snapshot-delete')return state.managementController.previewDelete('snapshots',{ids:[value]});
  if(name==='job-cancel'||name==='job-retry'){
    const reviewed=state.jobs.find(job=>job.job_id===value);if(!reviewed)return;
    const current=(await api.read('jobs.get',{path:{id:value}})).data;
    if(current.revision!==reviewed.revision){state.jobs=state.jobs.map(job=>job.job_id===value?current:job);announce(ui('job_changed',state.language));return;}
    if(name==='job-retry'&&!await askReview(ui('retry_confirm',state.language)))return;
    const page=await write(name==='job-cancel'?'ui.jobs.cancel':'ui.jobs.retry',name==='job-cancel'?{}:{expected_revision:current.revision},{id:value});if(page){state.jobs=state.jobs.map(job=>job.job_id===value?page.data:job);watchJob(page.data,()=>{});render();}return;
  }
  if(name==='turn-step')return selectStep({source_id:element.dataset.source,type:'step',id:value},{full:true,snapshotId:state.conversation?.snapshot_id});
  if(name==='turns-more')return openSession(state.conversation.data.session.session_id,state.conversation.data.session.source_id,true);
  if(name==='graph')return loadGraph(value||null);
  if(name==='graph-more')return loadGraph(state.graph.turnId,true);
  if(name==='sessions-cancel'){channels.sessions.cancel();state.sessions.status='cancelled';render();return;}
  if(name==='list-cancel'){channels.list.cancel();state.list.status='cancelled';render();return;}
  if(name==='conversation-cancel'){channels.conversation.cancel();state.conversationStatus='cancelled';render();return;}
  if(name==='graph-cancel'){channels.graph.cancel();state.graph.status='cancelled';render();return;}
  if(name==='graph-close'){channels.graph.cancel();state.graph=null;render();return;}
  if(name==='copy-line'){await navigator.clipboard.writeText(state.lines.find(line=>line.line_id===value).proxy_url);announce(ui('copied',state.language));return;}
  if(name==='stop')return stopRecording(state,{review:askReview,t:key=>ui(key,state.language),render});
  if(name==='start-line'){
    const result=await write('recording.start',{mode:'manual',line_ids:[value],expected_runtime_revision:state.runtime.runtime_revision});if(result){state.runtime=result.data.runtime;await refreshRuntime();}return;
  }

  if(name==='raw'){
    const pane=value==='preview'?'request':value;const ref=state.controllers[value].snapshot().ref;
    const outline=state.cache.get(state.controllers[value].snapshot().outlineKey);
    return state.managementController.downloadRaw({path:{id:ref.id},params:{direction:pane,...(outline?{snapshot_id:outline.snapshot_id}:{})}},`${ref.id}-${pane}.bin`);
  }
}
root.addEventListener('click',event=>{
  const target=event.target.closest('[data-action], [data-step], [data-session]');if(!target)return;
  const run=()=>target.dataset.action?action(target.dataset.action,target.dataset.value,target):target.dataset.step?selectStep({source_id:target.dataset.source,type:'step',id:target.dataset.step},{snapshotId:state.list.pages.find(page=>page.data.items.some(item=>item.step_id===target.dataset.step))?.snapshot_id}):openSession(target.dataset.session,target.dataset.source);
  Promise.resolve(navigation&&navigationAction(target)?navigation.perform(run):run()).catch(error=>{if(error.name!=='AbortError')fail(error);});
});
root.addEventListener('input',event=>{const {id,value}=event.target;if(event.target.dataset.displayField){const field=event.target.dataset.displayField;editDisplay(state,field,field==='visible'?event.target.checked:field==='list_fraction'?Number(value)/100:Number(value),event.target.dataset.column);return;}if(event.target.dataset.modelField&&state.modelDraft){const key=event.target.dataset.modelField;state.modelDraft[key]=key==='chunk_chars'?Number(value):value;state.modelDirty=true;return;}if(state.modelReview&&id==='review-language'){state.modelReview.target_language=value;return;}if(state.modelReview&&id==='review-chunk'){state.modelReview.chunk_chars=Number(value);return;}if(id==='action-review-value'){reviewController.edit(value);return;}if(id==='graph-search'&&state.graph){state.graph.search=value;scheduleRender();}else if(id==='session-search')state.sessionSearch=value;else if(id==='snapshot-search')state.snapshotQuery=value;else if(['snapshot-name','snapshot-note','snapshot-tags'].includes(id)&&state.snapshotDraft)state.snapshotDraft[id.slice(9)]=value;else if(id.startsWith('part-search-')){state.partSearch[id.slice(12)]=value;scheduleRender();}else if(Object.hasOwn(state.filters,id))state.filters[id]=value;else if(id==='upstream-url')state.upstreamDraft=value;});
root.addEventListener('change',event=>{if(event.target.id!=='translation-language')return;const target_language=event.target.value;write('ui.config.save',{expected_revision:state.settings.revision,changes:{translation:{target_language}}}).then(page=>{if(page)state.settings=page.data;render();}).catch(error=>{fail(error);render();});});
root.addEventListener('change',event=>{const {id,value}=event.target;if(event.target.dataset.displayField){const field=event.target.dataset.displayField;editDisplay(state,field,field==='visible'?event.target.checked:field==='list_fraction'?Number(value)/100:Number(value),event.target.dataset.column);preferenceSaver?.save();render();return;}if(event.target.dataset.modelField&&state.modelDraft){const key=event.target.dataset.modelField;state.modelDraft[key]=key==='chunk_chars'?Number(value):value;state.modelDirty=true;render();return;}if(state.modelReview&&id==='review-profile'){state.modelReview.profile_id=value;state.modelReview.chunk_chars=state.settings.model_profiles.find(profile=>profile.profile_id===value)?.chunk_chars||4000;render();return;}if(state.modelReview&&id==='review-prompt'){state.modelReview.prompt_profile=value;return;}if(event.target.dataset.importDomain){const file=event.target.files?.[0];if(file)state.managementController.importFile(event.target.dataset.importDomain,file).catch(fail);return;}if(id==='storage-source'){state.storageSource=value;state.storageDates=[];render();return;}if(event.target.dataset.storageDay){const day=event.target.dataset.storageDay;state.storageDates=event.target.checked?[...new Set([...state.storageDates,day])]:state.storageDates.filter(item=>item!==day);render();return;}if(id==='ui-language'){state.language=value;/* A stale notice would keep speaking the previous language. */state.notice=null;document.getElementById('announcer').textContent='';}else if(id==='ui-theme')state.appearance=value;else if(id==='ui-scale')state.scale=Number(value);else if(id==='ui-density')state.density=value;else if(id==='ui-body-size')state.bodySize=Number(value);else return;preferenceSaver?.save();render();});
root.addEventListener('toggle',event=>{if(!renderBusy&&event.target.isConnected&&event.target.matches('details[data-filter-details]'))state.filterPanelOpen=event.target.open;},true);
root.addEventListener('toggle',event=>{if(!renderBusy&&event.target.isConnected&&event.target.matches('details[data-turn]')){const id=event.target.dataset.turn;state.openTurns=event.target.open?[...new Set([...state.openTurns,id])]:state.openTurns.filter(v=>v!==id);}},true);
root.addEventListener('input',event=>{const {id,value}=event.target;if(id==='analysis-query')state.analysisDrafts.search.q=value;else if(id==='analysis-tool-name')state.analysisDrafts.tools.tool=value;});
root.addEventListener('change',event=>{const {id,value}=event.target;if(id==='compare-raw'){state.comparison={...state.comparison,showRaw:event.target.checked};render();}else if(id==='compare-part'||id==='compare-normalize'){state.comparison={...state.comparison,...(id==='compare-part'?{part:value}:{normalize:event.target.checked})};clearComparisonResults();render();}else if(id==='analysis-tool-group')state.analysisDrafts.tools.group_by=value;else if(id==='analysis-match')state.analysisDrafts.search.match=value;else if(id==='analysis-zone')state.analysisDrafts.search.zone=value;else if(id==='analysis-category')state.analysisDrafts.unknowns.category=value;else if(event.target.dataset.statDimension){const selected=state.analysisDrafts.stats.group_by,name=event.target.dataset.statDimension;state.analysisDrafts.stats.group_by=event.target.checked?[...new Set([...selected,name])].slice(0,3):selected.filter(item=>item!==name);render();}});
root.addEventListener('input',event=>{const {id,value}=event.target;if(['retention_days','cache_days'].includes(id)){state.retentionController.edit(id,value===''?null:Number(value));return;}if(['filter-session','filter-exclude_session','filter-client_session_id'].includes(id))state.filters[id.slice(7)]=value;const field=event.target.dataset.clientField;if(field&&event.target.tagName!=='SELECT'&&event.target.type!=='checkbox')state.clientsController.change(field,event.target.value);});
root.addEventListener('change',event=>{const {id,value}=event.target;if(id==='source-scope'){state.filters.source=value;refreshDates();render();return;}if(id==='filter-star'){state.filters.star=value;return;}if(event.target.dataset.filterField){const field=event.target.dataset.filterField;state.filters[field]=field==='tool'?value:[...event.target.selectedOptions].map(option=>option.value);return;}const field=event.target.dataset.clientField;if(field&&(event.target.tagName==='SELECT'||event.target.type==='checkbox'))state.clientsController.change(field,event.target.type==='checkbox'?event.target.checked:event.target.value);});
root.addEventListener('input',event=>{if(event.target.id==='annotation-note')state.annotationController.edit(event.target.value);else if(event.target.id==='connection-upstream')state.connectionsController.change('upstream',event.target.value);});
root.addEventListener('change',event=>{const target=event.target;if(target.dataset.snapshotSelect){const ids=state.snapshotSelection||[];state.snapshotSelection=target.checked?[...new Set([...ids,target.dataset.snapshotSelect])]:ids.filter(id=>id!==target.dataset.snapshotSelect);render();return;}if(target.id==='connection-mode')state.connectionsController.change('mode',target.value);else if(target.id==='recording-mode')state.connectionsController.change('default_mode',target.value);else if(target.id==='recording-auto')state.connectionsController.change('auto_start',target.checked);else if(target.dataset.autoLine){const ids=state.connections.draft.line_ids;state.connectionsController.change('line_ids',target.checked?[...new Set([...ids,target.dataset.autoLine])]:ids.filter(id=>id!==target.dataset.autoLine));}});
root.addEventListener('submit',event=>{
  if(event.target.id==='annotation-form'){event.preventDefault();state.annotationController.save().catch(fail);return;}
  if(event.target.id==='connection-form'){event.preventDefault();state.connectionsController.register().catch(fail);return;}
  if(event.target.id==='recording-preferences-form'){event.preventDefault();state.connectionsController.save().catch(fail);return;}
  if(event.target.id==='retention-form'){event.preventDefault();state.retentionController.prepare().catch(fail);return;}
  if(event.target.id==='client-profile-form'){event.preventDefault();state.clientsController.save().catch(fail);return;}
  if(event.target.id.startsWith('analysis-')){event.preventDefault();const key=event.target.id.split('-')[1];runAnalysis(key).catch(fail);return;}
  if(event.target.id==='model-settings-form'){event.preventDefault();saveModel().catch(fail);return;}
  if(event.target.id==='action-review-form'){event.preventDefault();reviewController.accept();render();return;}
  if(event.target.id==='model-review-form'){event.preventDefault();submitModelReview().catch(fail);return;}
  if(event.target.id==='snapshot-search-form'){event.preventDefault();state.snapshotController.list({q:state.snapshotQuery}).catch(fail);return;}
  if(event.target.id==='snapshot-metadata-form'){event.preventDefault();saveSnapshot().catch(fail);return;}
  event.preventDefault();const task=event.target.id==='scope-form'?applyScope:event.target.id==='session-search-form'?(async()=>{state.sessionQuery=state.sessionSearch.trim();state.sessions.status='idle';await loadList('sessions');}):event.target.id==='line-form'?(async()=>{const page=await write('ui.lines.save',{upstream_url:state.upstreamDraft,origin_kind:'manual'});if(page){if(!state.lines.some(line=>line.line_id===page.data.line_id))state.lines.push(page.data);state.upstreamDraft='';await refreshRuntime();}}):null;
  Promise.resolve(['scope-form','session-search-form'].includes(event.target.id)?navigation.perform(task):task?.()).catch(fail);
});
document.addEventListener('keydown',event=>{
  if(workspaceKey(event,{state,root,history:navigation,action:(...args)=>action(...args).catch(fail),review:askReview,t:key=>ui(key,state.language)}))return;
  if(state.modelReview||state.review){if(event.key==='Escape'){event.preventDefault();if(state.review)reviewController.dismiss();else state.modelReview=null;render();return;}if(event.key==='Tab'){const controls=[...root.querySelectorAll('.model-review button:not([disabled]),.model-review input:not([disabled]),.model-review select:not([disabled])')],first=controls[0],last=controls.at(-1);if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus();}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus();}}return;}
  const row=event.target.closest('[data-step]');if(row&&['ArrowDown','ArrowUp','Home','End','Enter'].includes(event.key)){event.preventDefault();if(event.key==='Enter')row.click();else{const items=state.list.pages.flatMap(page=>page.data.items);const index=event.key==='Home'?0:event.key==='End'?items.length-1:Number(row.dataset.index)+(event.key==='ArrowDown'?1:-1);const item=items[index];if(item){const height={compact:30,standard:36,comfortable:42}[state.density];const container=root.querySelector('[data-scroll="requests"]');if(index*height<container.scrollTop||index*height>container.scrollTop+container.clientHeight-height)container.scrollTop=Math.max(0,index*height-container.clientHeight/2);state.tableScroll=container.scrollTop;render();document.getElementById(`row-${item.step_id}`)?.focus({preventScroll:true});}}}
  if(event.key==='Escape'&&state.clients?.review){event.preventDefault();state.clientsController?.dismiss();return;}
  if(event.key==='Escape'&&state.full){event.preventDefault();state.full=false;render();}
});
root.addEventListener('scroll',event=>{const element=event.target;if(element.dataset?.scroll==='requests'){const previous=Math.floor(state.tableScroll/36);state.tableScroll=element.scrollTop;state.tableHeight=element.clientHeight;if(Math.floor(state.tableScroll/36)!==previous)scheduleRender();}},true);
async function start() {
  const abort=new AbortController();const timer=setTimeout(()=>abort.abort(),10000);
  let bootstrap;
  try{[state.contracts,bootstrap]=await Promise.all([loadContracts({signal:abort.signal}),loadUiBootstrap()]);}finally{clearTimeout(timer);}
  const mirror=displayMirror(state.contracts,globalThis.localStorage);applyDisplay(state,mirror.load().value);disposeSystemAppearance=observeSystemAppearance(globalThis,state,applyAppearance);
  api=createApiClient({origin:location.origin,contracts:state.contracts});disposeEditing=installEditing({root,t:key=>ui(key,state.language),onError:announce});
  disposeSplitResize=installSplitResize({root,getMode:()=>state.splitMode,onPreview:ratio=>{document.documentElement.style.setProperty('--list-track',`${ratio}fr`);document.documentElement.style.setProperty('--reader-track',`${1-ratio}fr`);},onCommit:ratio=>{if(editDisplay(state,'list_fraction',ratio))preferenceSaver?.save();}});
  if(bootstrap?.ui_token){api.setUiToken(bootstrap.ui_token);state.authorized=true;state.controllerId=bootstrap.control_session_id||null;}
  bootstrap=null;polling=createPoller();jobWatcher=createJobWatcher({poller:polling,read:(id,signal)=>api.read('jobs.get',{path:{id},signal}),onJob:job=>{state.jobs=[...state.jobs.filter(item=>item.job_id!==job.job_id),job];scheduleRender();},onError:fail,onTerminalFailure:()=>announce(ui('job_unfinished',state.language))});
  state.annotationController=createAnnotationsController({api,write,onChange:annotation=>{state.annotation=annotation;scheduleRender();},onError:fail});
  state.connectionsController=createConnectionsController({api,contracts:state.contracts,write,getSettings:()=>state.settings,onSettings:settings=>{state.settings=settings;},getRuntime:()=>state.runtime,readRuntime:refreshRuntime,review:(key,line)=>askReview(ui(key,state.language)+'\n\n'+line.upstream+'\n'+line.proxy_url),onChange:connections=>{state.connections=connections;state.lines=connections.lines;scheduleRender();},onError:fail});
  state.managementController=createManagementController({api,contracts:state.contracts,write,watchJob,refreshSources:()=>state.discoveryController.sources(),onChange:value=>{state.management=value;scheduleRender();},onFinished:async(domain,kind,job)=>{if(domain==='snapshots'){if(kind==='delete')state.snapshotSelection=(state.snapshotSelection||[]).filter(id=>!job.result_ref?.object_ids?.includes(id));if(kind==='delete'&&job.result_ref?.object_ids?.includes(state.snapshotDraft?.id)){state.snapshotController.clearDetail();state.snapshotDraft=null;}await state.snapshotController.list({q:state.snapshotQuery});}else await loadManagement('storage');announce(ui('saved',state.language));}});
  state.nativeUpdate=typeof globalThis.pywebview?.api?.install_update==='function';state.nativeRelease=typeof globalThis.pywebview?.api?.open_releases==='function';state.updatesController=createUpdatesController({api,contracts:state.contracts,write,watchJob,getRuntime:()=>state.runtime,readRuntime:refreshRuntime,dirty:()=>hasUnsavedChanges(state),onChange:updates=>{state.updates=updates;scheduleRender();},onError:fail});
  state.retentionController=createRetentionController({api,contracts:state.contracts,write,onSettings:settings=>{state.settings=settings;},onChange:(retention,kind)=>{state.retention=retention;if(kind!=='edit'||!refreshRetentionEdit(root,state))scheduleRender();},onError:fail});
  state.discoveryController=createDiscoveryController({api,contracts:state.contracts,origin:location.origin,authorized:state.authorized,watchJob,onChange:discovery=>{state.discovery=discovery;scheduleRender();queueMicrotask(()=>{refreshDates();if(shouldFollow(state,{selection:globalThis.getSelection()?.toString()}))loadList().catch(fail);});},onError:fail});
  state.nativeDirectory=typeof globalThis.pywebview?.api?.choose_directory==='function';state.clientsController=createClientsController({api,contracts:state.contracts,write,getSettings:()=>state.settings,onSettings:settings=>{state.settings=settings;},getRuntime:()=>state.runtime,readRuntime:refreshRuntime,refreshLines:()=>state.connectionsController.load(),onChange:clients=>{state.clients=clients;scheduleRender();},onError:fail});
  state.modelResultsController=createModelResultsController({api,contracts:state.contracts,cache:state.cache,origin:location.origin,onChange:value=>{state.modelResults=value;scheduleRender();}});
  state.snapshotController=createSnapshotsController({api,contracts:state.contracts,cache:state.cache,origin:location.origin,checkBudget:snapshots=>withinBudget({snapshots}),onChange:snapshots=>{state.snapshots=snapshots;scheduleRender();}});
  for(const pane of ['preview','request','response'])state.controllers[pane]=createDetailsController({api,contracts:state.contracts,cache:state.cache,origin:location.origin,onChange:reader=>{state.readers[pane]=reader;scheduleRender();}});
  state.scope=scopeFromInputs();render();
  await refreshRuntime();
  if(state.authorized&&state.contracts.has('ui.config.get')){try{const page=await api.read('ui.config.get');state.settings=page.data;state.language=page.data.language;state.appearance=page.data.appearance;state.scale=page.data.scale;state.density=page.data.display.density;state.bodySize=page.data.display.text_size;state.display=structuredClone(page.data.display);mirror.saveConfirmed(page.data);}catch(error){fail(error);}}
  preferenceSaver=createPreferenceSaver({state,timezone,write,read:()=>api.read('ui.config.get'),mirror,onChange:scheduleRender,onError:fail,restoreWorkspace:()=>restoreWorkspace(state,localDate)});
  const route=parseHash(location.hash,{timezone});if(route.kind==='restore-workspace')restoreWorkspace(state,localDate);
  if(route.params?.since){state.filters.since=localDate(new Date(route.params.since));state.filters.until=localDate(new Date(route.params.until));state.scope={...state.scope,since:route.params.since,until:route.params.until};}
  if(route.params?.source){state.scope.source=route.params.source;state.filters.source=route.params.source;}
  Promise.all([state.discoveryController.sources(),state.discoveryController.vocabulary(),state.discoveryController.facets(state.scope)]).catch(fail);
  if(route.path==='/recording/sessions'||route.path==='/recording/timeline'||(route.kind==='restore-workspace'&&state.view==='sessions')){state.view='sessions';await loadList('sessions');if(route.params?.session)await openSession(route.params.session,route.params.source);}
  else if(workspaceRouteView(route.path)!=='requests')await navigate(workspaceRouteView(route.path));
  else {await loadList();if(route.params?.step)await selectStep({source_id:route.params.source,type:'step',id:route.params.step},{full:true});}
  navigation=createUiNavigation({state,root,render,onError:fail,timezone,cancelReads:()=>{copyAbort?.abort();Object.values(channels).forEach(channel=>channel.cancel());}});navigation.ready();
  // Native desktop owns the control-session heartbeat. Browser polling reads only.
  polling.subscribe('runtime',{read:signal=>api.read('runtime.get',{signal}),interval:3000},{received:page=>{const prevState=state.runtime?.recording_state,changed=stableJson(state.runtime?.recording_sessions||[])!==stableJson(page.data.recording_sessions),revisionChanged=state.runtime?.runtime_revision!==page.data.runtime_revision;state.runtime=page.data;const warning=root.querySelector('[data-recording-warning]');if(warning)warning.innerHTML=recordingWarning(page.data,key=>ui(key,state.language));if(revisionChanged&&state.view==='connect')state.connectionsController.load().catch(fail);if(revisionChanged&&state.view==='connect'&&state.contracts.has('clients.list'))state.clientsController.load().catch(fail);if(prevState&&prevState!==page.data.recording_state){scheduleRender();return;}if(changed){const owners=root.querySelector('[data-recording-owners]');if(owners)owners.innerHTML=recordingOwners(state);}const label=root.querySelector('[data-runtime-label]'),dot=root.querySelector('[data-runtime-dot]');if(label)label.textContent=recordingLabel(page.data,key=>ui(key,state.language));dot?.classList.toggle('recording',page.data.recording_state==='recording');},failed:fail});
  polling.subscribe('new-records',{read:()=>state.view==='requests'?state.discoveryController.count({catalogRevision:state.runtime?.catalog_revision??null}):null,interval:4000},{received:()=>{},failed:fail});
  document.addEventListener('visibilitychange',()=>polling.setVisible(!document.hidden));
  if(state.authorized)await globalThis.pywebview?.api?.workspace_ready?.();
}
window.addEventListener('pagehide',()=>{disposed=true;preferenceSaver?.dispose();disposeSystemAppearance?.();navigation?.dispose();disposeEditing?.();disposeSplitResize?.();reviewController.dispose();copyAbort?.abort();Object.values(channels).forEach(channel=>channel.dispose());Object.values(state.controllers).forEach(controller=>controller.dispose());state.snapshotController?.dispose();state.managementController?.dispose();state.modelResultsController?.dispose();state.clientsController?.dispose();state.discoveryController?.dispose();state.retentionController?.dispose();state.connectionsController?.dispose();state.annotationController?.dispose();state.updatesController?.dispose();Object.values(state.analysisControllers).forEach(controller=>controller.dispose());polling?.dispose();api?.dispose();state.cache.clear();});
start().catch(error=>{root.setAttribute('aria-busy','false');root.innerHTML=`<main class="boot" role="alert"><h1>CC Wire Analyzer</h1><p>${escapeText(error.message)}</p><button type="button" id="reload">重新连接 / Reconnect</button></main>`;document.getElementById('reload').addEventListener('click',()=>location.reload());});
