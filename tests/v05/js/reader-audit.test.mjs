// Synthetic contract regressions, not browser acceptance.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {createDetailsController} from '../../../src/static/v05/services/details.mjs';
import {createCache} from '../../../src/static/v05/services/cache.mjs';
import {graphModel} from '../../../src/static/v05/views/timeline.mjs';
import {renderRuntime,recordingWarning,recordingLabel} from '../../../src/static/v05/views/runtime.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {guide,operation,object,envelope,deferred} from './support.mjs';
const source='11111111-1111-4111-8111-111111111111',ref={source_id:source,id:'st_one',type:'step'};
const descriptor=(id)=>({part_id:id,field:'text',read_link:`/api/steps/st_one/parts/${id}?field=text&snapshot_id=qs_sample`});
function registry(){const params=object({source:{type:'string'},view:{type:'string'},snapshot_id:{type:'string'},cursor:{type:'string'},field:{type:'string'}},[]);return createContracts(guide(['get','request','response','part'].map(id=>operation('steps.'+id,'GET',id==='get'?'/api/steps/{id}':id==='part'?'/api/steps/{id}/parts/{part}':'/api/steps/{id}/'+id,{params_schema:params,output_schema:{type:'object'}}))));}
const outline=()=>envelope({step:{step_id:ref.id,source_id:source},parts:[descriptor('initial')],pending:false});
function directed(parts,next=null){const page=envelope({step_id:ref.id,direction:'request',parts});page.next.page=next;page.truncated=Boolean(next);return page;}
test('directed directory follows its own continuation, merges all entries and retains selected text',async()=>{
  const first=directed([descriptor('one')],'/api/steps/st_one/request?cursor=second'),second=directed([descriptor('two')]);
  const text=envelope({part_id:'one',field:'text',text:'😀',offset_chars:0,total_chars:1,is_last:true,content_hash:'a'.repeat(64)});
  const queue=[outline(),first,text,second],calls=[],cache=createCache(),controller=createDetailsController({api:{async read(op,args){calls.push({op,args});return queue.shift();}},contracts:registry(),cache,origin:'http://localhost:5000'});
  await controller.open(ref,{direction:'request'});assert.equal(controller.snapshot().outlineNext,first.next.page);
  await controller.select('one','text');await controller.moreOutline();const state=controller.snapshot();
  assert.deepEqual(cache.get(state.outlineKey).data.parts.map(p=>p.part_id),['one','two']);assert.equal(state.outlineNext,null);
  assert.equal(controller.loadedText({requireComplete:true}),'😀');assert.equal(calls.at(-1).op,'steps.request');controller.dispose();
});
test('foreign, duplicate and stale outline pages cannot replace the current directory',async()=>{
  for(const mutate of [page=>page.snapshot_id='another',page=>page.data.parts=[descriptor('one')],page=>{page.data.parts=[];page.next.page='/api/steps/st_one/request?cursor=next';}]){
    const next=directed([descriptor('two')]);mutate(next);const queue=[outline(),directed([descriptor('one')],'/api/steps/st_one/request?cursor=second'),next],cache=createCache();
    const controller=createDetailsController({api:{async read(){return queue.shift();}},contracts:registry(),cache,origin:'http://localhost:5000'});
    await controller.open(ref,{direction:'request'});await controller.moreOutline();assert.equal(controller.snapshot().error.code,'contract_invalid');assert.equal(cache.get(controller.snapshot().outlineKey).data.parts.length,1);controller.dispose();
  }
  const late=deferred(),queue=[outline(),directed([descriptor('one')],'/api/steps/st_one/request?cursor=second'),late.promise,outline()],cache=createCache();
  const controller=createDetailsController({api:{async read(){return queue.shift();}},contracts:registry(),cache,origin:'http://localhost:5000'});
  await controller.open(ref,{direction:'request'});const waiting=controller.moreOutline();controller.cancelOutline();await controller.open(ref);late.resolve(directed([descriptor('late')]));await waiting;
  assert.equal(cache.get(controller.snapshot().outlineKey).data.parts[0].part_id,'initial');controller.dispose();
});
test('large DAG windows are bounded and retain off-window relationship evidence',()=>{
  const nodes=Array.from({length:261},(_,i)=>({step_id:String(i),turn_id:'turn',lane_id:'lane'})),edges=[{relation_id:'outside',from_ref:{id:'80'},to_ref:{id:'2'}}];
  const model=graphModel([envelope({nodes,edges,lanes:[{lane_id:'lane'}],coverage:{total_steps:261}})],'turn',80);
  assert.equal(model.nodes.length,80);assert.equal(model.start,80);assert.equal(model.end,160);assert.equal(model.total,261);assert.equal(model.positions.has('2'),false);assert.equal(model.edges.length,1);
});
test('runtime errors remain visible while forwarding is active and instances do not pretend unchecked is offline',()=>{
  const runtime={recording_state:'faulted',active_connections:2,active_lines:1,health:{recording:'degraded',capture:{failed_count:3,dropped_count:1,last_error:'<script>bad</script>'}},instance_id:'instance',version:'0.5',pid:1,port:5000};
  for(const language of ['zh','en','ja']){const t=key=>ui(key,language),warning=recordingWarning(runtime,t);assert.ok(warning.includes(t('recording_degraded')));assert.ok(!warning.includes('<script>'));assert.equal(recordingLabel(runtime,t),t('recording_faulted'));
    const html=renderRuntime({runtime,system:{data:{home:'<unsafe>',logs:'log',discovery_home:'discovery',platform:'test',python_version:'3',sqlite_version:'3',instances:[{instance_id:'other',status:'unchecked',port:5001,version:null}],truncated:true}}},t);assert.ok(html.includes(t('system_unchecked')));assert.ok(html.includes(t('system_truncated')));assert.ok(!html.includes('<unsafe>'));
  }
});

test('current recording alerts clear after recovery while restore and client failures remain visible',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language);
    const healthy={health:{recording:'healthy',capture:{failed_count:3,dropped_count:1,last_error:null}}};
    assert.equal(recordingWarning(healthy,t),'');
    const restore=recordingWarning({health:{...healthy.health,restore:{status:'external_change'}}},t);
    assert.ok(restore.length>0&&!restore.includes('external_change'));
    const client=recordingWarning({health:{...healthy.health,clients:{last_error:'client_config_invalid'}}},t);
    assert.ok(client.length>0&&!client.includes('client_config_invalid'));
  }
});
