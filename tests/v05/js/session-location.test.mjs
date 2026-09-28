import test from 'node:test';
import assert from 'node:assert/strict';
import {locateStep} from '../../../src/static/v05/services/session-location.mjs';
import {readPrepared} from '../../../src/static/v05/services/prepared-query.mjs';
import {renderSessions} from '../../../src/static/v05/views/sessions.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {guide,operation,object,envelope,deferred} from './support.mjs';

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
    const t=key=>ui(key,language),state={language,sessionSearch:'',sessions:{pages:[],status:'idle'},locateOrigin:{},openTurns:['t'],conversationStatus:'ready',conversation:{data:{session:{session_id:'s',source_id:'source'},turns:[{turn_id:'t',ordinal:140,step_ids:[],origin:'human',end_state:'unknown',last_termination:'end_turn',input_preview:'Synthetic'}]},next:{page:null}}};
    const html=renderSessions(state,t,()=> '');assert.ok(html.includes(t('last_termination')));assert.ok(html.includes(t('termination_end_turn')));assert.ok(html.includes(t('termination_notice')));assert.ok(html.includes(t('located_directory')));assert.ok(!html.includes(t('empty')));
  }
});
