import test from 'node:test';
import assert from 'node:assert/strict';
import {createAnalysisController} from '../../../src/static/v05/services/analysis.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {renderAnalysis} from '../../../src/static/v05/views/analysis.mjs';
import {changesResults,changeRows} from '../../../src/static/v05/views/timing.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {guide,operation,object,envelope,deferred} from './support.mjs';
const registry=()=>createContracts(guide([operation('search.list','GET','/api/search',{params_schema:object({cursor:{type:'string'},source:{type:'string'},q:{type:'string'},limit:{type:'integer'},max_bytes:{type:'integer'}},[]),output_schema:{type:'object'}})]));
const data=(items=[],next=null,snapshot='fixed')=>({...envelope({items}),snapshot_id:snapshot,next:{page:next,parts:[]}});
test('compact changes decode each page dictionary and retain unknown predecessor',()=>{
  const columns=['step_id','capture_state','parse_state','reasoning_presence','reasoning_plain_chars','system_change','tools_change','parameter_state','changed_names','compared_step_id'];
  const first={columns,rows:[[0,0,0,1,null,2,2,2,[],null]],dictionaries:{step_ids:['first'],states:['complete','absent','unknown']}};
  const second={columns,rows:[[0,0,0,1,20,2,2,2,['<unsafe>'],1]],dictionaries:{step_ids:['second','first'],states:['complete','present','changed']}};
  assert.equal(changeRows(first)[0].compared_step_id,null);
  assert.equal(changeRows(second)[0].parameter_changes.compared_step_id,'first');
  assert.equal(changeRows(second)[0].reasoning_presence,'present');
  for(const language of ['zh','en','ja']){
    const html=changesResults({pages:[{data:first},{data:second}]},key=>ui(key,language));
    assert.ok(html.includes('&lt;unsafe&gt;')&&!html.includes('<unsafe>'));
    assert.ok(html.includes('second')&&!html.includes('undefined'));
  }
});
test('analysis deferral follows the frozen continuation and cancellation never accepts a late completion',async()=>{
  const waiting=[],seen=[];const controller=createAnalysisController({api:{async read(op,args){seen.push(args);return args.params.cursor?data([{snippet:'ready'}]):{...data([], '/api/search?cursor=ready'),data:{job:{job_id:'job',state:'running'}}};}},contracts:registry(),operation:'search.list',origin:'http://localhost',watchJob:(job,done)=>waiting.push(done)});
  await controller.run({scope:{source:'source'},params:{q:'first'}});assert.equal(controller.snapshot().status,'preparing');assert.equal(controller.snapshot().pages.length,0);
  await waiting[0]();assert.equal(controller.snapshot().pages[0].data.items[0].snippet,'ready');assert.deepEqual(seen[1].params,{cursor:'ready'});assert.equal(controller.snapshot().scope.source,'source');
  await controller.run({params:{q:'cancel'}});controller.cancel();await waiting[1]();assert.equal(controller.snapshot().status,'cancelled');assert.equal(seen.length,3);
});
test('analysis rejects different snapshots, foreign continuations and over-budget pages without losing prior evidence',async()=>{
  let mode='normal';const controller=createAnalysisController({api:{async read(op,args){return args.params.cursor?data([{snippet:'wrong'}],null,'different'):data([{snippet:mode==='large'?'x'.repeat(4096):'kept'}],'/api/search?cursor=next');}},contracts:registry(),operation:'search.list',origin:'http://localhost',maxBytes:3000,watchJob(){}});
  await controller.run();await controller.more();assert.equal(controller.snapshot().status,'error');assert.equal(controller.snapshot().pages[0].data.items[0].snippet,'kept');
  await assert.rejects(controller.run({link:'https://outside.invalid/api/search?cursor=next'}));
  mode='large';await controller.run();assert.equal(controller.snapshot().status,'error');assert.equal(controller.snapshot().pages.length,0);
});
test('late analysis from a replaced scope cannot restore old rows or replace current errors',async()=>{
  const pending=deferred();const controller=createAnalysisController({api:{read:(_,args)=>args.params.q==='old'?pending.promise:Promise.resolve(data([{snippet:'new'}]))},contracts:registry(),operation:'search.list',origin:'http://localhost',watchJob(){}});
  const old=controller.run({params:{q:'old'}});await controller.run({params:{q:'new'}});pending.resolve(data([{snippet:'old'}]));await old;assert.equal(controller.snapshot().pages[0].data.items[0].snippet,'new');controller.dispose();
});
test('four analysis views retain counts, missing denominators and hostile original text in all three languages',()=>{
  const text='<img src=x onerror=1>',viewData={
    search:{items:[{step_id:'opaque',zone:'request.text',snippet:text,start_char:4,end_char:8,match_kind:'literal',source_refs:[],read_link:'/api/steps/opaque/parts/p'}],index_coverage:{pending:3}},
    stats:{dimensions:['model'],totals:{step_count:2,usage:{input:{sum:null,known:0,missing:2}}},groups:[{values:{model:text},step_count:2,usage:{input:{sum:null,known:0,missing:2}}}],denominators:{input:0},missing_counts:{model:0}},
    errors:{items:[{category:'http',count:2,http_status:500,gateway_host:text,first_seen:'first',last_seen:'last',raw_message:text,raw_message_truncated:true,raw_message_link:null,sample_step_ids:['opaque'],parameter_distribution:[],session_ids:[],request_kinds:{},raw_fingerprint:'raw',display_fingerprint:'display',normalization_version:'one'}]},
    unknowns:{items:[{category:'unknown_field',occurrences:3,affected_steps:2,client:'client',provider:'vendor',protocol_path:text,handling:'unavailable',responsibility:'undetermined',reason_code:'unknown',samples:[{step_id:'opaque',preview:text}],first_seen:'first',last_seen:'last'}],correlations_link:null},
  };
  for(const language of ['zh','en','ja'])for(const [view,body]of Object.entries(viewData)){
    const state={view,language,contracts:{get:()=>({spec:{params_schema:{properties:{category:{enum:['unknown_field']},group_by:{items:{enum:['model','usage']}}}}}})},analysisDrafts:{search:{q:'term',match:'literal',zone:'all_zones'},stats:{group_by:['model']},unknowns:{category:''}},analysis:{[view]:{status:'ready',scope:{source:'local'},pages:[envelope(body)],next:null}}};
    const html=renderAnalysis(state,key=>ui(key,language));assert.ok(!html.includes('<img'));assert.ok(html.includes('&lt;img'));assert.ok(!html.includes('undefined'));
    if(view==='stats'){assert.ok(html.includes('—'));assert.ok(html.includes(ui('usage_missing',language)));}
  }
});
