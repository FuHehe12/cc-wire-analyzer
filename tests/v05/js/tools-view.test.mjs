import test from 'node:test';
import assert from 'node:assert/strict';
import {createAnalysisController} from '../../../src/static/v05/services/analysis.mjs';
import {createAnalysisActions} from '../../../src/static/v05/services/analysis-actions.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {renderTools} from '../../../src/static/v05/views/tools.mjs';
import {renderSessions} from '../../../src/static/v05/views/sessions.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {guide,operation,object,envelope} from './support.mjs';
const registry=createContracts(guide([operation('tools.result','GET','/api/tool-calls/{id}/result',{params_schema:object({cursor:{type:'string'}},[]),output_schema:{type:'object'}})]));
const result=(offset=0,text='A😀',next='/api/tool-calls/c/result?cursor=next')=>({...envelope({tool_call_id:'c',occurrence_id:'r',content:{kind:'text',content_hash:'hash',total_chars:3,offset_chars:offset,text}}),next:{page:next,parts:[]}});
test('tool detail, source and result stay on the list snapshot without resending filters',async t=>{
  const original=globalThis.location;
  globalThis.location=new URL('http://localhost');
  t.after(()=>{if(original===undefined)delete globalThis.location;else globalThis.location=original;});
  const contracts=createContracts(guide([
    operation('tools.get','GET','/api/tool-calls/{id}'),
    operation('tools.result','GET','/api/tool-calls/{id}/result'),
    operation('steps.part','GET','/api/steps/{id}/parts/{part}',{params_schema:object({snapshot_id:{type:'string'}})}),
  ]));
  const scope={source:'local',since:'2026-08-01T00:00:00.000Z',until:'2026-08-02T00:00:00.000Z',model:['demo']};
  const state={contracts,analysisControllers:{},analysis:{tools:{scope,snapshotId:'qs_sample'}}};
  const reads=[];
  const api={async read(name,{path,params}){
    reads.push({name,path,params});
    return envelope(name==='tools.get'?{call:{tool_call_id:'call'}}:{});
  }};
  const actions=createAnalysisActions({state,getApi:()=>api,available:()=>true,fail:assert.fail,scheduleRender(){},withinBudget(){}});
  await actions.openTool('call');
  await actions.branch('steps.part','/api/steps/step/parts/part?snapshot_id=qs_sample','tool-detail');
  await actions.openToolResult('result');
  assert.deepEqual(reads.map(row=>row.name),['tools.get','steps.part','tools.result']);
  assert.deepEqual(reads.map(row=>row.path.id),['call','step','call']);
  assert.equal(reads[2].params.occurrence_id,'result');
  for(const key of ['tool-detail','branch','tool-result']){
    assert.deepEqual(state.analysis[key].scope,scope);
    assert.equal(state.analysis[key].snapshotId,'qs_sample');
  }
  for(const {name,params} of reads){
    assert.equal(params.snapshot_id,'qs_sample');
    assert.deepEqual(Object.keys(scope).filter(key=>key in params),[],name);
  }
});
test('tool occurrences concatenate Unicode positions and reject changed result identity or skipped ranges',async()=>{
  for(const invalid of ['occurrence','offset','hash',null]){
    const controller=createAnalysisController({contracts:registry,operation:'tools.result',origin:'http://localhost',watchJob(){},api:{async read(_,options){if(!options.params.cursor)return result();const page=result(invalid==='offset'?3:2,'B',null);if(invalid==='occurrence')page.data.occurrence_id='different';if(invalid==='hash')page.data.content.content_hash='different';return page;}}});
    await controller.run({path:{id:'c'}});await controller.more();assert.equal(controller.snapshot().status,invalid?'error':'ready');assert.equal(controller.snapshot().pages.length,invalid?1:2);controller.dispose();
  }
});
test('tool details expose occurrences and interval evidence without claiming success in three languages',()=>{
  const hostile='<img onerror=x>',call={tool_call_id:'call',step_id:'step',name:hostile,namespace:null,state:'pending',execution:'client',visible_result_count:2,input_link:'/api/steps/step/parts/p',reasons:[],pairing_evidence:[]};
  const occurrence={occurrence_id:'result',error_marker:'no_error_flag',pairing_state:'paired',content_ref:{unicode_chars:3,utf8_bytes:6},paired_tool_call_ids:['call'],candidate_tool_call_ids:[],duplicate_of:null};
  const state={analysisDrafts:{tools:{tool:'',group_by:'none'}},analysis:{tools:{status:'ready',pages:[envelope({items:[call]})]},'tool-detail':{status:'ready',pages:[envelope({call,results:[occurrence],result_return_gaps:[{value_ms:null,missing_reason:'unobserved'}]})]},'tool-result':{status:'ready',pages:[result(0,hostile,null)]}}};
  for(const lang of ['zh','en','ja']){const t=key=>ui(key,lang),html=renderTools(state,t);assert.ok(!html.includes('<img'));assert.ok(html.includes('&lt;img'));assert.ok(html.includes(t('tool_observed')));assert.ok(html.includes(t('tool_no_error_flag')));assert.ok(html.includes('unobserved'));assert.ok(!html.includes('undefined'));}
});
test('turn directory uses available ingestion number and localized input/end evidence before graph loading',()=>{
  const state={list:{pages:[envelope({items:[{step_id:'step-one',ingest_seq:81}]})]},sessions:{status:'ready',pages:[],next:null},sessionSearch:'',conversationStatus:'ready',openTurns:['turn'],conversation:{...envelope({session:{session_id:'session',source_id:'source',input_preview:'synthetic'},turns:[{turn_id:'turn',ordinal:1,step_ids:['step-one','step-other'],input_preview:'synthetic',origin:'human',end_state:'unknown'}]}),next:{page:null}}};
  for(const lang of ['zh','en','ja']){const t=key=>ui(key,lang),html=renderSessions({...state,language:lang},t,()=> '');assert.ok(html.includes('#81'));assert.ok(html.includes(t('record_ref')));assert.ok(html.includes(t('turn_end_unknown')));assert.ok(!html.includes('human / unknown'));assert.ok(!html.includes('#undefined'));}
});
