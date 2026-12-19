import test from 'node:test';
import assert from 'node:assert/strict';
import {locateStep} from '../../../src/static/v05/services/session-location.mjs';
import {readGraphBatch,sessionSnapshot} from '../../../src/static/v05/services/session-pages.mjs';
import {graphModel,renderTimeline} from '../../../src/static/v05/views/timeline.mjs';
import {readPrepared} from '../../../src/static/v05/services/prepared-query.mjs';
import {renderSessions} from '../../../src/static/v05/views/sessions.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {guide,operation,object,envelope,deferred} from './support.mjs';

function graphPage(id,number,edges=[],next=null) {
  const page=envelope({nodes:[{step_id:'step'+number,lane_id:id,ingest_seq:number,started_at:{utc_us:number}}],
    lanes:[{lane_id:id,session_id:id}],edges,coverage:{total_steps:2}});
  page.next.page=next;
  return page;
}
const parent={relation_id:'edge',state:'accepted',type:'parent_session',from_ref:{type:'session',id:'p'},to_ref:{type:'session',id:'c'}};
const graphRequest={root:'p',snapshotId:'qs_sample',graph:{pages:[]},includeChildren:true};

test('a session graph reads reported children on the same snapshot with independent cursors',async()=>{
  const pages={p:graphPage('p',1,[parent,parent,{...parent,state:'conflict',to_ref:{type:'session',id:'bad'}}],'p2'),
    c:graphPage('c',2,[parent],'c2'),p2:graphPage('p',4,[parent]),c2:graphPage('c',3)};
  const calls=[], read=async(id,link)=>{calls.push([id,link]);return pages[link||id];};
  let graph=await readGraphBatch({...graphRequest,read});
  while(graph.next&&calls.length<6)graph=await readGraphBatch({...graphRequest,graph,read});
  assert.deepEqual(calls,[['p',undefined],['c',undefined],['p','p2'],['c','c2']]);
  const model=graphModel(graph.pages);
  assert.equal(model.loaded,4);assert.equal(model.total,4);
  assert.deepEqual(model.nodes.map(n=>n.ingest_seq),[1,2,3,4]);
  assert.deepEqual(model.lanes.map(l=>l.session_id),['p','c']);
  assert.deepEqual(model.edges,[parent]);
  const html=renderTimeline({graph,conversation:{data:{session:{source_id:'test'}}}},key=>ui(key,'zh'));
  assert.match(html,/data-graph-step="step2" data-lane="c"/);
  assert.match(html,/父子会话 · 证据支持/);
  assert.doesNotMatch(html,/data-from=/); // The relationship does not name the dispatch step.
});

test('loading related graphs is bounded, resumes nested children and ignores cycles',async()=>{
  const links=(p,children)=>children.map(c=>({...parent,relation_id:p+c,from_ref:{type:'session',id:p},to_ref:{type:'session',id:c}}));
  const calls=[],read=async id=>{
    calls.push(id);
    return graphPage(id,calls.length,links(id,id==='p'?['c','d','e','f']:id==='c'?['p','g']:[]));
  };
  const graph=await readGraphBatch({...graphRequest,read});
  assert.deepEqual(calls,['p','c','d','e']);
  const last=await readGraphBatch({...graphRequest,graph,read});
  assert.deepEqual(calls,['p','c','d','e','f','g']);
  assert.equal(last.next,null);
  await assert.rejects(readGraphBatch({...graphRequest,read:async id=>{
    if(id==='p')return read(id);
    throw new DOMException('Stopped','AbortError');
  }}),{name:'AbortError'});
});

test('local or filtered graphs never widen the directory and reject a changed child snapshot',async()=>{
  const scope={since:'start',until:'end'},sessions={pages:[envelope({items:[{session_id:'p',source_id:'test'}]})]};
  const lookup=filters=>sessionSnapshot({scope:filters,sessions,list:{pages:[]}},'p','test');
  assert.equal(lookup(scope),'qs_sample');
  for(const filters of [{},{...scope,session:'p'},{...scope,client_session_id:'native'}])assert.equal(lookup(filters),null);
  const read=async id=>{assert.equal(id,'p');return graphPage(id,1,[parent]);};
  for(const override of [{graph:{pages:[],turnId:'t'}},{includeChildren:false},{excludeSession:'c'}]){
    assert.equal((await readGraphBatch({...graphRequest,...override,read})).pages.length,1);
  }
  const child=async id=>id==='p'?read(id):{...graphPage(id,2),snapshot_id:'changed'};
  await assert.rejects(readGraphBatch({...graphRequest,read:child}),/Snapshot changed/);
  const filtered=await readGraphBatch({...graphRequest,read:async id=>{
    if(id==='p')return read(id);
    throw Object.assign(new Error('outside filter'),{code:'not_found'});
  }});
  assert.equal(filtered.pages.length,1);assert.equal(filtered.next,null);
});

test('uncertain turns and auxiliary or unassigned records stay visible and openable',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language),state={language,sessionSearch:'',sessions:{pages:[],status:'idle'},openTurns:[],conversationStatus:'ready',conversation:{data:{session:{session_id:'s',source_id:'source'},turns:[{turn_id:'t',step_ids:['step1'],origin:'human',end_state:'unknown',coverage:['predecessor_unresolved']}],unresolved_step_ids:['auxiliary1','orphan2']},next:{page:null}}};
    const html=renderSessions(state,t,()=> '');
    assert.match(html,/data-value="auxiliary1"/);assert.match(html,/data-value="orphan2"/);
    assert.ok(html.includes(t('turn_predecessor_unresolved')));assert.ok(html.includes(t('unassigned_steps')));
  }
});

test('recording location loads the fixed turn directory beyond 100, then finds the selected node window',async()=>{
  const state={view:'sessions'},calls=[];
  const step={session_id:'session',source_id:'source',turn_id:'turn140',step_id:'step139'};
  async function openSession(id,source,append=false){calls.push(append);const count=append?state.conversation.data.turns.length+50:50;state.conversation={data:{session:{session_id:id},turns:Array.from({length:Math.min(count,140)},(_,i)=>({turn_id:'turn'+(i+1)}))},next:{page:count<140?'frozen-next':null}};state.conversationStatus='ready';}
  async function loadGraph(turnId,append=false){const nodes=Array.from({length:append?50:100},(_,i)=>({step_id:'step'+(i+(append?100:0)),turn_id:turnId}));state.graph={turnId,status:'ready',next:append?null:'frozen-graph',pages:[...(append?state.graph.pages:[]),{data:{nodes}}]};}
  const result=await locateStep(step,{current:()=>state,openSession,loadGraph});
  assert.deepEqual(calls,[false,true,true]);assert.equal(result.state,'located');assert.deepEqual(state.openTurns,['turn140']);assert.equal(state.graph.windowStart,129);
  const unknown=await locateStep({...step,turn_id:null},{current:()=>state,openSession,loadGraph});assert.equal(unknown.state,'turn_unknown');
});

test('location stops after cancellation or a directory that makes no progress',async()=>{
  const state={view:'sessions'},step={session_id:'session',turn_id:'later'};let calls=0;
  const result=await locateStep(step,{current:()=>state,openSession:async()=>{calls++;state.conversation={data:{session:{session_id:'session'},turns:[]},next:{page:'same'}};state.conversationStatus='ready';},loadGraph:()=>assert.fail('wrong graph')});
  assert.equal(result.state,'interrupted');assert.equal(calls,2);
});

test('prepared reads wait for job completion and cancellation stops a pending shared-job wait',async()=>{
  const registry=createContracts(guide([operation('sessions.get','GET','/api/sessions/{id}',{params_schema:object({cursor:{type:'string'}},[]),output_schema:{type:'object'}})]));
  const task=envelope({job:{job_id:'job'}});task.next.page='/api/sessions/s?cursor=frozen';
  let finish,calls=0;const signal=new AbortController();
  const run=readPrepared({api:{read:async()=>++calls===1?task:envelope({turns:['target']})},contracts:registry,operation:'sessions.get',options:{path:{id:'s'}},origin:'http://localhost',signal:signal.signal,watchJob:(job,done)=>{finish=done;}});
  await Promise.resolve();assert.equal(calls,1);finish({state:'succeeded'});assert.deepEqual((await run).data.turns,['target']);
  const abort=new AbortController(),waiting=deferred();
  const pending=readPrepared({api:{read:async()=>task},contracts:registry,operation:'sessions.get',options:{},origin:'http://localhost',signal:abort.signal,watchJob:()=>waiting.resolve()});
  await waiting.promise;abort.abort();await assert.rejects(pending,{name:'AbortError'});
});

test('turn directory distinguishes last model stop reason from turn completion in all languages',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language),state={language,sessionSearch:'',sessions:{pages:[],status:'idle'},locateOrigin:{},openTurns:['t'],conversationStatus:'ready',conversation:{data:{session:{session_id:'s',source_id:'source'},turns:[{turn_id:'t',ordinal:140,step_ids:[],origin:'human',end_state:'unknown',last_termination:'normal',input_preview:'Synthetic'}]},next:{page:null}}};
    const html=renderSessions(state,t,()=> '');assert.ok(html.includes(t('last_termination')));assert.ok(html.includes(t('termination_normal')));assert.ok(html.includes(t('termination_notice')));assert.ok(html.includes(t('located_directory')));assert.ok(!html.includes(t('empty')));
  }
});
