// feature_ids: APP-02, PRO-05, SEQ-05, CON-02, NFR-07, NFR-08
import {loadContracts, loadUiBootstrap} from './services/bootstrap.mjs';
import {createApiClient, createWriteIntent} from './services/http.mjs';
import {createCache} from './services/cache.mjs';
import {createDetailsController} from './services/details.mjs';
import {createReadChannel, continuation} from './services/query.mjs';
import {createPoller} from './services/polling.mjs';
import {parseHash, serializeRoute} from './core/router.mjs';
import {stableJson} from './core/json.mjs';
import {byteLength} from './core/json.mjs';
import {errorPresentation} from './services/errors.mjs';
import {renderWorkspace, escapeText, recordingOwners} from './views/workspace.mjs';
import {ui} from './i18n/workspace.mjs';
import {preferredPart} from './views/parts.mjs';
import {createSnapshotsController} from './services/snapshots.mjs';
import {installUnsavedFlag} from './core/drafts.mjs';

const root=document.getElementById('app');
let disposed=false, api, polling, copyAbort=null, renderBusy=false, selectionEpoch=0;
const actionsInFlight=new Map(), uncertainWrites=new Map(), jobSubscriptions=new Map();
const timezone=Intl.DateTimeFormat().resolvedOptions().timeZone;
const channels={list:createReadChannel(),sessions:createReadChannel(),conversation:createReadChannel(),graph:createReadChannel()};
const list=()=>({status:'idle',pages:[],next:null});
const localDate=date=>new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,16);
const today=new Date(); today.setHours(0,0,0,0); const tomorrow=new Date(today);tomorrow.setDate(tomorrow.getDate()+1);
const state={view:'requests',full:false,language:'zh',appearance:'system',scale:100,authorized:false,controllerId:null,contracts:null,cache:createCache({structuredBytes:8*1024*1024}),controllers:{},readers:{},tableScroll:0,tableHeight:600,
  runtime:null,list:list(),sessions:list(),conversation:null,graph:null,snapshots:null,snapshotController:null,snapshotQuery:'',snapshotDraft:null,selected:null,sessionSearch:'',sessionQuery:'',partSearch:{},openTurns:[],lines:[],jobs:[],error:null,notice:null,copying:null,
  filters:{since:localDate(today),until:localDate(tomorrow),client:'',model:''},scope:{source:'local'},settings:null,density:'standard',bodySize:16,preferenceDirty:false,settingsSaved:false,upstreamDraft:''};
installUnsavedFlag(globalThis,()=>state);
let savedScroll={}, rerenderPending=false;
function applyAppearance() {
  document.documentElement.lang=state.language;
  document.documentElement.dataset.theme=state.appearance==='system'?(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'):state.appearance;
  document.documentElement.style.zoom=String(state.scale/100);
  document.documentElement.style.setProperty('--body-size',`${state.bodySize}px`);
  document.documentElement.style.setProperty('--row-height',`${{compact:30,standard:36,comfortable:42}[state.density]}px`);
}
function render() {
  if(disposed||!state.contracts)return;
  renderBusy=true;
  const positions=Object.fromEntries([...root.querySelectorAll('[data-scroll]')].map(el=>[el.dataset.scroll,{top:el.scrollTop,left:el.scrollLeft}]));
  if(!state.full)savedScroll={...savedScroll,...positions};
  const active=document.activeElement;const focus=active?.id;const selection=active instanceof HTMLInputElement?{start:active.selectionStart,end:active.selectionEnd}:null;
  root.innerHTML=renderWorkspace(state);root.setAttribute('aria-busy','false');applyAppearance();
  for(const el of root.querySelectorAll('[data-scroll]')) {const pos=positions[el.dataset.scroll]||savedScroll[el.dataset.scroll];if(pos){el.scrollTop=pos.top;el.scrollLeft=pos.left;}}
  if(focus){const el=document.getElementById(focus);el?.focus({preventScroll:true});if(selection&&el instanceof HTMLInputElement&&['text','search','url'].includes(el.type))el.setSelectionRange(selection.start,selection.end);}
  renderBusy=false;
}
function scheduleRender(){if(!rerenderPending){rerenderPending=true;queueMicrotask(()=>{rerenderPending=false;render();});}}
function announce(message){state.notice=message;document.getElementById('announcer').textContent=message;scheduleRender();}
function fail(error){const details=errorPresentation(error,{language:state.language,errorCatalog:state.contracts.guide.errors,actionCatalog:state.contracts.guide.actions,fallback:ui(error.code==='cache_budget'?'range_limit':'failed',state.language)});state.error=[details.title,details.reason,details.code,details.requestId].filter(Boolean).join(' · ');scheduleRender();}
function available(operation){if(!state.contracts.has(operation)){announce(ui('unavailable',state.language));return false;}return true;}
function withinBudget(next) {const values={list:state.list.pages,sessions:state.sessions.pages,conversation:state.conversation,graph:state.graph?.pages||[],snapshots:state.snapshots,...next};if(byteLength(values)>16*1024*1024){const error=new Error(ui('range_limit',state.language));error.code='cache_budget';throw error;}}
function scopeFromInputs(){const value={source:'local',since:new Date(state.filters.since).toISOString(),until:new Date(state.filters.until).toISOString()};if(Date.parse(value.since)>=Date.parse(value.until))throw new Error('The end must follow the start');for(const key of ['client','model'])if(state.filters[key].trim())value[key]=[state.filters[key].trim()];return value;}
async function loadList(kind='list',append=false,resume=null) {
  const operation=kind==='list'?'steps.list':'sessions.list';if(!available(operation))return;
  const previous=state[kind];if(append&&previous.status==='loading')return;
  const options=resume|| (append?continuation(state.contracts,operation,previous.next,location.origin):{params:{...state.scope,limit:50,max_bytes:262144,...(kind==='list'?{fields:'summary'}:{...(state.sessionQuery?{q:state.sessionQuery}:{}),order:'recent_input'})}});
  const ticket=channels[kind].begin(JSON.stringify(state.scope));previous.status='loading';state.error=null;render();
  await channels[kind].settle(ticket,signal=>api.read(operation,{...options,signal}),page=>{
    if(page.data.job){previous.status='preparing';watchJob(page.data.job,()=>{if(channels[kind].matches(ticket))return loadList(kind,append,continuation(state.contracts,operation,page.next.page,location.origin));});scheduleRender();return;}
    if(append&&previous.pages.length&&(page.snapshot_id!==previous.pages[0].snapshot_id||page.as_of!==previous.pages[0].as_of))throw new Error('Snapshot changed');
    const pages=append?[...previous.pages,page]:[page];withinBudget({[kind]:pages});state[kind]={status:page.coverage.complete?'ready':'partial',pages,next:page.next.page};if(kind==='list'&&!append)state.tableScroll=0;scheduleRender();
  },error=>{previous.status='error';fail(error);});
}
async function selectStep(ref,{full=false}={}) {
  const epoch=++selectionEpoch;
  if(full&&!state.full)savedScroll={...savedScroll,...Object.fromEntries([...root.querySelectorAll('[data-scroll]')].map(el=>[el.dataset.scroll,{top:el.scrollTop,left:el.scrollLeft}]))};
  copyAbort?.abort();state.selected=ref;state.full=full;state.error=null;
  history.replaceState(null,'',serializeRoute({path:'/recording/requests',params:{source:ref.source_id,step:ref.id,since:state.scope.since,until:state.scope.until}},{timezone}));
  if(full){render();let outline=state.controllers.preview.snapshot();if(outline.ref?.id!==ref.id||!outline.outlineKey){await state.controllers.preview.open(ref);if(epoch!==selectionEpoch)return;outline=state.controllers.preview.snapshot();}const page=state.cache.get(outline.outlineKey);if(!page)return;
    await Promise.all(['request','response'].map(async pane=>{await state.controllers[pane].open(ref,{direction:pane,snapshotId:page.snapshot_id});if(epoch===selectionEpoch)await selectFirst(pane);}));}
  else {render();await state.controllers.preview.open(ref);if(epoch===selectionEpoch)await selectFirst('preview');}
}
async function selectFirst(pane){const reader=state.controllers[pane].snapshot();const part=preferredPart(state.cache.get(reader.outlineKey)?.data.parts||[],pane);if(part)await state.controllers[pane].select(part.part_id,part.field);}
async function openSession(id,source,append=false,resume=null) {
  if(!available('sessions.get'))return;
  if(!append&&!resume){channels.graph.cancel();state.graph=null;}
  const options=resume||(append?continuation(state.contracts,'sessions.get',state.conversation.next.page,location.origin):{path:{id},params:{...state.scope,source,limit:50,max_bytes:262144}});
  const ticket=channels.conversation.begin(id);
  await channels.conversation.settle(ticket,signal=>api.read('sessions.get',{...options,signal}),page=>{
    if(page.data.job){watchJob(page.data.job,()=>{if(channels.conversation.matches(ticket))return openSession(id,source,append,continuation(state.contracts,'sessions.get',page.next.page,location.origin));});return;}
    if(append){if(page.snapshot_id!==state.conversation.snapshot_id)throw new Error('Snapshot changed');const combined={...page,data:{...page.data,turns:[...state.conversation.data.turns,...page.data.turns]}};withinBudget({conversation:combined});state.conversation=combined;}
    else {withinBudget({conversation:page});state.conversation=page;state.openTurns=page.data.turns.slice(0,1).map(turn=>turn.turn_id);}scheduleRender();
  },fail);
}
async function loadGraph(turnId=null,append=false,resume=null) {
  if(!available('sessions.timeline')||!state.conversation)return;
  const session=state.conversation.data.session,operation='sessions.timeline';
  if(!append&&!resume)state.graph={turnId,pages:[],next:null,status:'loading'};
  const graph=state.graph;
  const options=resume||(append?continuation(state.contracts,operation,graph.next,location.origin):{path:{id:session.session_id},params:{snapshot_id:state.conversation.snapshot_id,limit:100,max_bytes:524288}});
  const ticket=channels.graph.begin(session.session_id);scheduleRender();
  await channels.graph.settle(ticket,signal=>api.read(operation,{...options,signal}),page=>{
    if(page.data.job){watchJob(page.data.job,()=>{if(channels.graph.matches(ticket))return loadGraph(turnId,append,continuation(state.contracts,operation,page.next.page,location.origin));});return;}
    if(append&&graph.pages[0].snapshot_id!==page.snapshot_id)throw new Error('Snapshot changed');
    const pages=append?[...graph.pages,page]:[page];withinBudget({graph:pages});state.graph={...graph,pages,next:page.next.page,status:'ready'};scheduleRender();
  },fail);
}
async function copyPart(pane,full) {
  copyAbort?.abort();const controller=new AbortController();copyAbort=controller;
  const reader=state.controllers[pane],original=reader.snapshot();
  state.copying=pane;scheduleRender();
  try {
  if(full)while(!reader.snapshot().complete&&reader.snapshot().next){controller.signal.throwIfAborted();await reader.more();const current=reader.snapshot();if(current.ref.id!==original.ref.id||current.part.part_id!==original.part.part_id||current.error)throw new Error('The selected content changed');}
  controller.signal.throwIfAborted();
  try {await navigator.clipboard.writeText(reader.loadedText({requireComplete:full}));announce(ui('copied',state.language));}catch{announce(ui('copy_failed',state.language));}
  } finally {if(copyAbort===controller){state.copying=null;scheduleRender();}}
}
async function write(operation,body,path={}) {
  if(!state.authorized){announce(ui('desktop_needed',state.language));return null;}if(!available(operation))return null;
  const key=stableJson({operation,body,path});
  if(actionsInFlight.has(key))return actionsInFlight.get(key);
  const intent=uncertainWrites.get(key)||createWriteIntent(state.contracts,operation,{body,path});
  const pending=api.write(intent).then(page=>{uncertainWrites.delete(key);return page;},error=>{if(error.code==='outcome_unknown')uncertainWrites.set(key,intent);throw error;}).finally(()=>actionsInFlight.delete(key));
  actionsInFlight.set(key,pending);return pending;
}
function watchJob(job,finished) {
  state.jobs=[...state.jobs.filter(item=>item.job_id!==job.job_id),job];
  if(jobSubscriptions.has(job.job_id))return;
  const stop=polling.subscribe(`job:${job.job_id}`,{read:signal=>api.read('jobs.get',{path:{id:job.job_id},signal}),isTerminal:page=>!['queued','running','cancelling'].includes(page.data.state)}, {received:page=>{state.jobs=state.jobs.map(item=>item.job_id===job.job_id?page.data:item);if(!['queued','running','cancelling'].includes(page.data.state)){stop();jobSubscriptions.delete(job.job_id);if(page.data.state==='succeeded')Promise.resolve(finished()).catch(fail);else announce(ui('preparation_failed',state.language));}scheduleRender();},failed:fail});
  jobSubscriptions.set(job.job_id,stop);
}
async function refreshRuntime(){const page=await api.read('runtime.get');state.runtime=page.data;scheduleRender();return page.data;}
async function navigate(view) {
  if(view==='capture')view='requests';copyAbort?.abort();state.full=false;state.view=view;state.error=null;render();
  if(view==='sessions'&&!state.sessions.pages.length)await loadList('sessions');
  if(view==='snapshots'&&available('snapshots.list'))await state.snapshotController.list({q:state.snapshotQuery});
  if(view==='jobs'&&state.authorized&&available('ui.jobs.list')){const page=await api.read('ui.jobs.list');state.jobs=page.data;scheduleRender();}
}
async function action(name,value,element) {
  if(name==='view')return navigate(value);
  if(name==='refresh')return loadList(state.view==='sessions'?'sessions':'list');
  if(name==='list-more')return loadList('list',true);
  if(name==='sessions-more')return loadList('sessions',true);
  if(name==='full')return selectStep(state.selected,{full:true});
  if(name==='back'){state.full=false;render();return;}
  if(name==='part'){copyAbort?.abort();const [pane,index]=value.split(':');const reader=state.controllers[pane].snapshot();const part=state.cache.get(reader.outlineKey)?.data.parts[Number(index)];if(part)await state.controllers[pane].select(part.part_id,part.field);return;}
  if(name==='part-more')return state.controllers[value].more();
  if(name==='copy'||name==='copy-full')return copyPart(value,name==='copy-full');
  if(name==='star'){
    const row=state.list.pages.flatMap(page=>page.data.items).find(item=>item.step_id===value);if(!row)return;
    const page=await write('ui.annotation.save',{expected_revision:row.annotation.revision,star:!row.annotation.star},{id:value});if(page)announce(ui('star_saved',state.language));return;
  }
  if(name==='snapshot-part'){
    const reader=state.controllers[value].snapshot();if(!reader.part)return;
    const name=prompt(ui('snapshot_name',state.language));if(name===null)return;
    const page=await write('ui.snapshots.create',{step_id:reader.ref.id,parts:[{part_id:reader.part.part_id,field:reader.part.field}],name,note:'',tags:[]});if(page)announce(`${ui('snapshot_saved',state.language)} · ${page.data.name}`);return;
  }
  if(name==='copy-cancel'){copyAbort?.abort();state.copying=null;render();return;}
  if(name==='snapshot-open'){
    await state.snapshotController.open(value);const detail=state.snapshots.detail?.data;if(detail?.snapshot.prompt_snapshot_id!==value)return;state.snapshotDraft={id:value,name:detail.snapshot.name,note:detail.snapshot.note,tags:detail.snapshot.tags.join(', ')};
    if(detail.sections[0])await state.snapshotController.select(detail.sections[0].section_id);scheduleRender();return;
  }
  if(name==='snapshot-section')return state.snapshotController.select(value);
  if(name==='snapshot-list-more')return state.snapshotController.list({q:state.snapshotQuery,append:true});
  if(name==='snapshot-sections-more')return state.snapshotController.open(state.snapshots.detail.data.snapshot.prompt_snapshot_id,{append:true});
  if(name==='snapshot-part-more')return state.snapshotController.more();
  if(name==='snapshot-copy'){await navigator.clipboard.writeText(state.snapshotController.text());announce(ui('copied',state.language));return;}
  if(name==='snapshot-delete'){
    const preview=(await write('ui.snapshots.delete.preview',{ids:[value]}))?.data;if(!preview)return;
    if(!confirm(`${ui('delete_confirm',state.language)}\n${preview.count} · ${preview.bytes} B`))return;
    if(preview.expires_at<=Date.now()*1000){announce(ui('preview_expired',state.language));return;}
    const page=await write('ui.snapshots.delete',{preview_token:preview.preview_token});if(page)watchJob(page.data,()=>state.snapshotController.list({q:state.snapshotQuery}));return;
  }
  if(name==='job-cancel'||name==='job-retry'){
    const reviewed=state.jobs.find(job=>job.job_id===value);if(!reviewed)return;
    const current=(await api.read('jobs.get',{path:{id:value}})).data;
    if(current.revision!==reviewed.revision){state.jobs=state.jobs.map(job=>job.job_id===value?current:job);announce(ui('job_changed',state.language));return;}
    if(name==='job-retry'&&!confirm(ui('retry_confirm',state.language)))return;
    const page=await write(name==='job-cancel'?'ui.jobs.cancel':'ui.jobs.retry',name==='job-cancel'?{}:{expected_revision:current.revision},{id:value});if(page){state.jobs=state.jobs.map(job=>job.job_id===value?page.data:job);watchJob(page.data,()=>{});render();}return;
  }
  if(name==='turn-step')return selectStep({source_id:element.dataset.source,type:'step',id:value},{full:true});
  if(name==='turns-more')return openSession(state.conversation.data.session.session_id,state.conversation.data.session.source_id,true);
  if(name==='graph')return loadGraph(value||null);
  if(name==='graph-more')return loadGraph(state.graph.turnId,true);
  if(name==='graph-close'){channels.graph.cancel();state.graph=null;render();return;}
  if(name==='copy-line'){await navigator.clipboard.writeText(state.lines.find(line=>line.line_id===value).proxy_url);announce(ui('copied',state.language));return;}
  if(name==='stop'){
    const review=(state.runtime?.recording_sessions||[]).map(session=>`${session.control_session_id}: ${session.line_ids.length} ${ui('lines',state.language)}`).join('\n');
    if(!state.authorized||!confirm(`${ui('stop_confirm',state.language)}\n\n${review}`))return;
    const result=await write('recording.stop',{expected_runtime_revision:state.runtime.runtime_revision});if(result){state.runtime=result.data;render();}return;
  }
  if(name==='start-line'){
    const result=await write('recording.start',{mode:'manual',line_ids:[value],expected_runtime_revision:state.runtime.runtime_revision});if(result){state.runtime=result.data.runtime;await refreshRuntime();}return;
  }
  if(name==='save-settings'){
    if(!state.settings||!state.authorized){announce(ui('desktop_needed',state.language));return;}
    const page=await write('ui.config.save',{expected_revision:state.settings.revision,changes:{appearance:state.appearance,language:state.language,scale:state.scale,display:{...state.settings.display,density:state.density,text_size:state.bodySize}}});
    if(page){state.settings=page.data;state.preferenceDirty=false;state.settingsSaved=true;render();}return;
  }
  if(name==='raw'){
    const pane=value==='preview'?'request':value;const ref=state.controllers[value].snapshot().ref;
    const outline=state.cache.get(state.controllers[value].snapshot().outlineKey);
    const bytes=await api.readRaw('steps.raw',{path:{id:ref.id},params:{direction:pane,...(outline?{snapshot_id:outline.snapshot_id}:{})}});
    // Original bytes open as a local Blob only; no recorded content gets HTML capability.
    const blob=new Blob([bytes.bytes],{type:'text/plain;charset=utf-8'});const url=URL.createObjectURL(blob);const link=document.createElement('a');link.href=url;link.download=`${ref.id}-${pane}-${bytes.range.start}-${bytes.range.end}.txt`;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);return;
  }
}
root.addEventListener('click',event=>{
  const target=event.target.closest('[data-action], [data-step], [data-session]');if(!target)return;
  const task=target.dataset.action?action(target.dataset.action,target.dataset.value,target):target.dataset.step?selectStep({source_id:target.dataset.source,type:'step',id:target.dataset.step}):openSession(target.dataset.session,target.dataset.source);
  Promise.resolve(task).catch(error=>{if(error.name!=='AbortError')fail(error);});
});
root.addEventListener('input',event=>{const {id,value}=event.target;if(id==='session-search')state.sessionSearch=value;else if(id==='snapshot-search')state.snapshotQuery=value;else if(['snapshot-name','snapshot-note','snapshot-tags'].includes(id)&&state.snapshotDraft)state.snapshotDraft[id.slice(9)]=value;else if(id.startsWith('part-search-')){state.partSearch[id.slice(12)]=value;scheduleRender();}else if(Object.hasOwn(state.filters,id))state.filters[id]=value;else if(id==='upstream-url')state.upstreamDraft=value;});
root.addEventListener('change',event=>{const {id,value}=event.target;if(id==='ui-language')state.language=value;else if(id==='ui-theme')state.appearance=value;else if(id==='ui-scale')state.scale=Number(value);else if(id==='ui-density')state.density=value;else if(id==='ui-body-size')state.bodySize=Number(value);else return;state.preferenceDirty=true;render();});
root.addEventListener('toggle',event=>{if(!renderBusy&&event.target.isConnected&&event.target.matches('details[data-turn]')){const id=event.target.dataset.turn;state.openTurns=event.target.open?[...new Set([...state.openTurns,id])]:state.openTurns.filter(v=>v!==id);}},true);
root.addEventListener('submit',event=>{
  if(event.target.id==='snapshot-search-form'){event.preventDefault();state.snapshotController.list({q:state.snapshotQuery}).catch(fail);return;}
  if(event.target.id==='snapshot-metadata-form'){event.preventDefault();const saved=state.snapshots.detail.data.snapshot,draft=state.snapshotDraft;if(!draft||draft.id!==saved.prompt_snapshot_id)return;write('ui.snapshots.update',{expected_revision:saved.revision,name:draft.name,note:draft.note,tags:draft.tags.split(',').map(value=>value.trim()).filter(Boolean)},{id:saved.prompt_snapshot_id}).then(page=>{if(page){announce(ui('saved',state.language));return action('snapshot-open',saved.prompt_snapshot_id);}}).catch(fail);return;}
  event.preventDefault();const task=event.target.id==='scope-form'?(async()=>{channels.list.dispose();channels.sessions.dispose();channels.list=createReadChannel();channels.sessions=createReadChannel();state.scope=scopeFromInputs();state.list=list();state.sessions=list();state.conversation=null;await loadList(state.view==='sessions'?'sessions':'list');})():event.target.id==='session-search-form'?(async()=>{state.sessionQuery=state.sessionSearch.trim();state.sessions.status='idle';await loadList('sessions');})():event.target.id==='line-form'?(async()=>{const page=await write('ui.lines.save',{upstream_url:state.upstreamDraft,origin_kind:'manual'});if(page){if(!state.lines.some(line=>line.line_id===page.data.line_id))state.lines.push(page.data);state.upstreamDraft='';await refreshRuntime();}})():null;
  Promise.resolve(task).catch(fail);
});
root.addEventListener('keydown',event=>{
  const row=event.target.closest('[data-step]');if(row&&['ArrowDown','ArrowUp','Enter'].includes(event.key)){event.preventDefault();if(event.key==='Enter')row.click();else{const items=state.list.pages.flatMap(page=>page.data.items);const index=Number(row.dataset.index)+(event.key==='ArrowDown'?1:-1);const item=items[index];if(item){const height={compact:30,standard:36,comfortable:42}[state.density];const container=root.querySelector('[data-scroll="requests"]');if(index*height<container.scrollTop||index*height>container.scrollTop+container.clientHeight-height)container.scrollTop=Math.max(0,index*height-container.clientHeight/2);state.tableScroll=container.scrollTop;render();document.getElementById(`row-${item.step_id}`)?.focus({preventScroll:true});}}}
  if(event.key==='Escape'&&state.full){event.preventDefault();state.full=false;render();}
});
root.addEventListener('scroll',event=>{const element=event.target;if(element.dataset?.scroll==='requests'){const previous=Math.floor(state.tableScroll/36);state.tableScroll=element.scrollTop;state.tableHeight=element.clientHeight;if(Math.floor(state.tableScroll/36)!==previous)scheduleRender();}},true);
async function start() {
  const abort=new AbortController();const timer=setTimeout(()=>abort.abort(),10000);
  let bootstrap;
  try{[state.contracts,bootstrap]=await Promise.all([loadContracts({signal:abort.signal}),loadUiBootstrap()]);}finally{clearTimeout(timer);}
  api=createApiClient({origin:location.origin,contracts:state.contracts});
  if(bootstrap?.ui_token){api.setUiToken(bootstrap.ui_token);state.authorized=true;state.controllerId=bootstrap.control_session_id||null;}
  bootstrap=null;polling=createPoller();
  state.snapshotController=createSnapshotsController({api,contracts:state.contracts,cache:state.cache,origin:location.origin,checkBudget:snapshots=>withinBudget({snapshots}),onChange:snapshots=>{state.snapshots=snapshots;scheduleRender();}});
  for(const pane of ['preview','request','response'])state.controllers[pane]=createDetailsController({api,contracts:state.contracts,cache:state.cache,origin:location.origin,onChange:reader=>{state.readers[pane]=reader;scheduleRender();}});
  state.scope=scopeFromInputs();render();
  await refreshRuntime();
  if(state.authorized&&state.contracts.has('ui.config.get')){try{const page=await api.read('ui.config.get');state.settings=page.data;state.language=page.data.language;state.appearance=page.data.appearance;state.scale=page.data.scale;state.density=page.data.display.density;state.bodySize=page.data.display.text_size;}catch(error){fail(error);}}
  const route=parseHash(location.hash,{timezone});
  if(route.params?.since){state.filters.since=localDate(new Date(route.params.since));state.filters.until=localDate(new Date(route.params.until));state.scope={...state.scope,since:route.params.since,until:route.params.until};}
  if(route.params?.source)state.scope.source=route.params.source;
  if(route.path==='/recording/sessions'||route.path==='/recording/timeline'){state.view='sessions';await loadList('sessions');if(route.params.session)await openSession(route.params.session,route.params.source);}
  else {await loadList();if(route.params?.step)await selectStep({source_id:route.params.source,type:'step',id:route.params.step},{full:true});}
  // Native desktop owns the control-session heartbeat. Browser polling reads only.
  polling.subscribe('runtime',{read:signal=>api.read('runtime.get',{signal}),interval:3000},{received:page=>{const changed=stableJson(state.runtime?.recording_sessions||[])!==stableJson(page.data.recording_sessions);state.runtime=page.data;if(changed){const owners=root.querySelector('[data-recording-owners]');if(owners)owners.innerHTML=recordingOwners(state);}const label=root.querySelector('[data-runtime-label]'),dot=root.querySelector('[data-runtime-dot]');if(label)label.textContent=ui(page.data.recording_state==='recording'?'recording':'stopped',state.language);dot?.classList.toggle('recording',page.data.recording_state==='recording');},failed:fail});
  document.addEventListener('visibilitychange',()=>polling.setVisible(!document.hidden));
}
window.addEventListener('pagehide',()=>{disposed=true;copyAbort?.abort();Object.values(channels).forEach(channel=>channel.dispose());Object.values(state.controllers).forEach(controller=>controller.dispose());state.snapshotController?.dispose();polling?.dispose();api?.dispose();state.cache.clear();});
start().catch(error=>{root.setAttribute('aria-busy','false');root.innerHTML=`<main class="boot" role="alert"><h1>CC Wire Analyzer</h1><p>${escapeText(error.message)}</p><button type="button" id="reload">重新连接 / Reconnect</button></main>`;document.getElementById('reload').addEventListener('click',()=>location.reload());});
