// Synthetic hostile text only; no local capture content is copied into fixtures.
import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {loadContracts} from '../../../src/static/v05/services/bootstrap.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {createDetailsController} from '../../../src/static/v05/services/details.mjs';
import {createCache} from '../../../src/static/v05/services/cache.mjs';
import {compileSchema} from '../../../src/static/v05/services/schema.mjs';
import {renderWorkspace,reader} from '../../../src/static/v05/views/workspace.mjs';
import {guide, operation, object, envelope} from './support.mjs';
import {rowWindow} from '../../../src/static/v05/views/window.mjs';
import {graphModel,renderTimeline,nodeLabel} from '../../../src/static/v05/views/timeline.mjs';
import {renderSessions} from '../../../src/static/v05/views/sessions.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';

test('formal entry resolves its complete named import graph without network or DOM rendering', () => {
  const entry=new URL('../../../src/static/v05/app.mjs',import.meta.url).href;
  const code=`const element={addEventListener(){},setAttribute(){}};globalThis.document={addEventListener(){},getElementById(){return element;}};globalThis.window={addEventListener(){}};globalThis.fetch=async()=>{throw new Error('isolated bootstrap rejection');};await import(${JSON.stringify(entry)});await new Promise(resolve=>setTimeout(resolve,0));if(!element.innerHTML.includes('isolated bootstrap rejection'))throw new Error('entry did not handle bootstrap failure');`;
  const env={...process.env};delete env.NODE_TEST_CONTEXT;
  const result=spawnSync(process.execPath,['--input-type=module','-e',code],{env,encoding:'utf8',timeout:5000});assert.equal(result.status,0,result.stderr);
});
test('large request tables use bounded rows without changing server ordering',()=>{
  const first=rowWindow(5000,0,36,600);assert.equal(first.start,0);assert.ok(first.end<50);
  const middle=rowWindow(5000,90000,36,600);assert.ok(middle.start>2400);assert.equal(middle.top+middle.bottom+(middle.end-middle.start)*36,5000*36);
  assert.deepEqual(rowWindow(0,0,36,600),{start:0,end:0,top:0,bottom:0});
});
test('local graph keeps only selected turn nodes and never invents missing relationships',()=>{
  const page=envelope({nodes:[{step_id:'a',turn_id:'one',lane_id:'main'},{step_id:'b',turn_id:'two',lane_id:'main'}],lanes:[{lane_id:'main'}],edges:[{relation_id:'r',from_ref:{id:'a'},to_ref:{id:'outside'},type:'unknown'}],coverage:{total_steps:100}});
  const graph=graphModel([page],'one');assert.equal(graph.nodes.length,1);assert.equal(graph.loaded,2);assert.equal(graph.total,100);assert.equal(graph.edges[0].to_ref.id,'outside');assert.equal(graph.positions.has('outside'),false);
});
test('session search, opening and deferred graph show explicit busy states instead of false empty counts',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language),state={language,sessions:{status:'loading',pages:[],next:null},sessionSearch:'demo',conversation:null,conversationStatus:'loading',openTurns:[]};
    const html=renderSessions(state,t,()=> '');assert.ok(html.includes('aria-busy="true"'));assert.ok(html.includes('sessions-cancel'));assert.ok(html.includes('conversation-cancel'));assert.ok(!html.includes(t('empty')));
    state.conversation={data:{session:{source_id:'source'}}};state.graph={status:'preparing',pages:[],turnId:null};
    const graph=renderTimeline(state,t);assert.ok(graph.includes(t('preparing')));assert.ok(graph.includes('graph-cancel'));assert.ok(!graph.includes(t('graph_count')));assert.ok(!graph.includes('graph-canvas'));
    state.graph.status='cancelled';assert.ok(renderTimeline(state,t).includes(t('read_cancelled')));
  }
});
test('graph node uses real ingestion number and input preview while missing evidence remains explicit',()=>{
  const t=key=>ui(key);const label=nodeLabel({step_id:'st_same_prefix_unique',ingest_seq:901,input_preview:'<img onerror=x>',kind:'other',status:'ok'},t);
  assert.equal(label.identity,'请求 #901');assert.equal(label.preview,'<img onerror=x>');
  const fallback=nodeLabel({step_id:'st_same_prefix_other',kind:'other',status:'ok'},t);assert.ok(fallback.identity.endsWith('…prefix_other'));assert.equal(fallback.preview,t('turn_input_missing'));
  const page=envelope({nodes:[{step_id:'a',ingest_seq:901,input_preview:'<img onerror=x>',kind:'other',status:'ok',lane_id:'main'}],lanes:[{lane_id:'main',identity_state:'unknown',label_ref:'example'}],edges:[],coverage:{total_steps:1}});
  const html=renderTimeline({conversation:{data:{session:{source_id:'source'}}},graph:{status:'ready',pages:[page]}},t);
  assert.ok(html.includes('请求 #901'));assert.ok(html.includes('&lt;img'));assert.ok(!html.includes('<img'));
});

test('bootstrap compiles only bounded JSON guide responses', async () => {
  const catalog=guide();
  const result=await loadContracts({fetchImpl:async url=>{assert.equal(url,'/api/ai-guide?topic=contracts&format=json');return new Response(JSON.stringify({data:catalog}),{headers:{'Content-Type':'application/json'}});}});
  assert.equal(result.has('sample.read'),true);
  await assert.rejects(loadContracts({fetchImpl:async()=>new Response('<html>',{headers:{'Content-Type':'text/html'}})}));
  await assert.rejects(loadContracts({fetchImpl:async()=>new Response(' '.repeat(1048577),{headers:{'Content-Type':'application/json'}})}));
});
test('settings property name constraints reject unknown columns and unsafe upstream keys', () => {
  const validate=compileSchema({type:'object',propertyNames:{enum:['started_at','status']},additionalProperties:{type:'integer',minimum:48}});
  assert.deepEqual(validate({status:100}),{status:100});
  assert.throws(()=>validate({unregistered:100}));assert.throws(()=>validate({status:20}));
});
test('panoramic request and response readers keep separate pinned outlines for one snapshot', async () => {
  const ref={source_id:'11111111-1111-4111-8111-111111111111',type:'step',id:'st_synthetic'};
  const registry=createContracts(guide(['get','request','response'].map(name=>operation(`steps.${name}`,'GET',`/api/steps/{id}${name==='get'?'':`/${name}`}`,{params_schema:object({},[]),output_schema:{type:'object'}}))));
  const cache=createCache();const api={async read(name){return envelope(name==='steps.get'?{step:{step_id:ref.id,source_id:ref.source_id},pending:false,parts:[]}:{step_id:ref.id,direction:name.split('.')[1],parts:[{part_id:name,field:'text'}]});}};
  const make=()=>createDetailsController({api,contracts:registry,cache,origin:'http://localhost:5150'});
  const request=make(),response=make();await request.open(ref,{direction:'request'});await response.open(ref,{direction:'response'});
  assert.notEqual(request.snapshot().outlineKey,response.snapshot().outlineKey);
  assert.equal(cache.get(request.snapshot().outlineKey).data.parts[0].part_id,'steps.request');
  assert.equal(cache.get(response.snapshot().outlineKey).data.parts[0].part_id,'steps.response');request.dispose();response.dispose();cache.clear();
});
test('three readers share identical pinned request pages while response content remains separate', async()=>{
  const ref={source_id:'11111111-1111-4111-8111-111111111111',type:'step',id:'st_synthetic'};
  const params=object({field:{type:'string'},snapshot_id:{type:'string'}},[]);
  const registry=createContracts(guide(['get','request','response','part'].map(name=>operation(`steps.${name}`,'GET',name==='part'?'/api/steps/{id}/parts/{part}':`/api/steps/{id}${name==='get'?'':`/${name}`}`,{params_schema:params,output_schema:{type:'object'}}))));
  const descriptor=id=>({part_id:id,field:'content',kind:'text',read_link:`/api/steps/${ref.id}/parts/${id}?field=content&snapshot_id=qs_sample`});
  const cache=createCache(),api={async read(name,options){if(name==='steps.part')return envelope({part_id:options.path.part,field:'content',offset_chars:0,text:options.path.part==='request'?'abc':'xyz',total_chars:3,content_hash:'a'.repeat(64),is_last:true});if(name==='steps.get')return envelope({step:{step_id:ref.id,source_id:ref.source_id},pending:false,parts:[descriptor('request'),descriptor('response')]});const direction=name.split('.')[1];return envelope({step_id:ref.id,direction,parts:[descriptor(direction)]});}};
  const readers=['preview','request','response'].map(()=>createDetailsController({api,contracts:registry,cache,origin:'http://localhost:5150'}));
  await readers[0].open(ref);await readers[0].select('request','content');
  await Promise.all(readers.slice(1).map(async(reader,index)=>{const direction=['request','response'][index];await reader.open(ref,{direction,snapshotId:'qs_sample'});await reader.select(direction,'content');assert.equal(reader.snapshot().error,null);}));
  assert.equal(readers[0].snapshot().pageKeys[0],readers[1].snapshot().pageKeys[0]);assert.notEqual(readers[1].snapshot().pageKeys[0],readers[2].snapshot().pageKeys[0]);
  assert.equal(readers[1].loadedText(),'abc');assert.equal(readers[2].loadedText(),'xyz');readers.forEach(reader=>reader.dispose());
});
test('a newly selected request cannot render or copy the previous request body',()=>{
  const stale={ref:{id:'st_old',source_id:'source'},outlineKey:'old',status:'ready',part:{part_id:'part',field:'text'},complete:true};
  const state={selected:{id:'st_new',source_id:'source'},readers:{request:stale},cache:{get:()=>({snapshot_id:'old',data:{parts:[]}})},controllers:{request:{loadedText:()=> 'OLD_BODY_MUST_NOT_APPEAR'}},contracts:createContracts(guide())};
  const html=reader(state,'request',key=>ui(key));
  assert.ok(!html.includes('OLD_BODY_MUST_NOT_APPEAR'));
  assert.ok(!html.includes('data-action="copy"'));
});
test('job inspection shows the requested job alone and keeps read-only access read-only',()=>{
  const job={operation_id:'cache.rebuild',state:'running',phase:'process',unit:'items',completed_units:1,total_units:4,cancellable:true,result_ref:null,object_ref:{type:'cache'},error:null};
  const jobs=['unrelated','job-to-inspect'].map(job_id=>({...job,job_id}));
  const contracts=createContracts(guide([operation('ui.jobs.list','GET','/api/ui/jobs',{audience:'ui'}),
    operation('ui.jobs.cancel','POST','/api/ui/jobs/{id}/cancel',{audience:'ui'})]));
  const state={view:'jobs',inspectedJobId:'job-to-inspect',jobs,contracts,list:{pages:[]},lines:[],filters:{}};
  for(const language of ['zh','en','ja']){
    const html=renderWorkspace({...state,language,authorized:false});
    assert.ok(html.includes('job-to-inspect')&&html.includes('1 / 4')&&!html.includes('unrelated'));
    assert.ok(!html.includes('job-cancel')&&!html.includes('job-retry'));
    const authorized=renderWorkspace({...state,language,authorized:true});
    assert.ok(authorized.includes(ui('all_jobs',language))&&!html.includes(ui('all_jobs',language)));
    const all=renderWorkspace({...state,language,inspectedJobId:null,authorized:true});
    assert.ok(all.includes('unrelated')&&all.includes('job-to-inspect'));
  }
});
test('formal workspace renders every language without interpreting recorded markup', () => {
  const hostile='<img src=x onerror="alert(1)">';
  const registry=createContracts(guide());
  const step={step_id:'st_synthetic',source_id:'11111111-1111-4111-8111-111111111111',ingest_seq:1,started_at:'2026-09-27T00:00:00Z',client:'synthetic',model:hostile,status:'ok',capture_state:'complete',parse_state:'complete',kind:'chat',duration:0,usage:{input:0,output:0},changes:{parameters:{state:'unknown',changed_names:[]}},annotation:{star:false,revision:0},preview:hostile};
  Object.assign(step,{membership:'unknown',session_id:null,turn_id:null,actor_id:null});step.changes.parameters.compared_step_id=null;
  const base={contracts:registry,full:false,language:'zh',appearance:'light',scale:100,authorized:false,filters:{since:'2026-09-27T00:00',until:'2026-09-28T00:00',client:'',model:''},list:{status:'ready',pages:[envelope({items:[step]})],next:null},sessions:{status:'ready',pages:[],next:null},readers:{},cache:createCache(),controllers:{},runtime:null,selected:null,sessionSearch:'',sessionQuery:'',openTurns:[],lines:[],jobs:[],error:null,notice:null,upstreamDraft:''};
  for(const language of ['zh','en','ja'])for(const view of ['requests','sessions','connect','settings','jobs']){
    const html=renderWorkspace({...base,language,view});assert.ok(html.includes('CC Wire Analyzer'));assert.ok(!html.includes('<img'));assert.ok(!html.includes('undefined'));if(view==='requests')assert.ok(html.includes('&lt;img'));
    assert.ok(html.includes('href="/view"'),'The readonly API browser needs a visible entry');
    if(view==='settings'){
      assert.ok(html.includes('data-scroll="settings"'),'Refreshing the update review must preserve the settings scroll position');
      assert.ok(!html.includes('data-action="save-settings"'),'Display preferences must save on change, without a separate submit button');
      const failed=renderWorkspace({...base,language,view,preferenceError:true,preferenceDirty:true});
      assert.ok(failed.includes('preferences-retry'));assert.ok(failed.includes('preferences-restore'));
    }
  }
});

test('expired panorama has a fresh query action and does not pretend parsing found no parts',()=>{
  const selected={id:'st_synthetic',source_id:'source'};
  for(const language of ['zh','en','ja']){
    const detail={ref:selected,status:'error',outlineStatus:'error',error:{code:'cursor_expired'}};
    const state={full:true,view:'requests',language,appearance:'light',scale:100,authorized:false,
      selected,contracts:createContracts(guide()),cache:createCache(),filters:{source:'local'},
      list:{pages:[]},sessions:{pages:[]},readers:{request:detail,response:detail},
      controllers:{request:{loadedText:()=>''},response:{loadedText:()=>''}}};
    const html=renderWorkspace(state);
    assert.ok(html.includes('data-action="refresh"'),`${language}: expired panorama must be recoverable`);
    assert.ok(html.includes(ui('refresh',language)));
    assert.ok(!html.includes(ui('no_parts',language)),'A failed request is not an empty parsed response');
  }
});
