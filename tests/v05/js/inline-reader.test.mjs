import test from 'node:test';
import assert from 'node:assert/strict';
import {createDetailsController} from '../../../src/static/v05/services/details.mjs';
import {defaultInlineParts, inlineId, readablePart} from '../../../src/static/v05/services/inline-reader.mjs';
import {createCache} from '../../../src/static/v05/services/cache.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {operation,guide,object,envelope,deferred} from './support.mjs';
import {renderContinuous} from '../../../src/static/v05/views/continuous.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
const params=object({source:{type:'string'},view:{type:'string'},snapshot_id:{type:'string'},field:{type:'string'},offset_chars:{type:'integer'}},[]);
const contracts=createContracts(guide([
  operation('steps.get','GET','/api/steps/{id}',{params_schema:params,output_schema:{type:'object'}}),
  operation('steps.part','GET','/api/steps/{id}/parts/{part}',{params_schema:params,output_schema:{type:'object'}}),
]));
const source='11111111-1111-4111-8111-111111111111',ref=id=>({source_id:source,type:'step',id});
const part=(id,extra={})=>({part_id:id,field:'content',kind:'text',direction:'response',visibility:'plain',read_link:`/api/steps/st_a/parts/${id}?field=content&snapshot_id=qs_sample`,...extra});
const outline=parts=>envelope({step:{step_id:'st_a',source_id:source},parts,pending:false});
const text=(id,value,offset=0,last=true)=>{
  const page=envelope({part_id:id,field:'content',offset_chars:offset,text:value,total_chars:3,content_hash:'a'.repeat(64),is_last:last});
  if(!last)page.next.page=`/api/steps/st_a/parts/${id}?field=content&snapshot_id=qs_sample&offset_chars=2`;
  return page;
};
test('continuous defaults expose current input and response while leaving old and encrypted content folded',()=>{
  assert.equal(readablePart(part('signature',{kind:'reasoning',field:'signature_ref',visibility:'plain'})),false);
  const parts=[part('old',{direction:'request',role:'user',message_index:0}),part('new',{direction:'request',role:'user',message_index:2}),part('answer'),part('thinking',{kind:'reasoning'}),part('secret',{kind:'reasoning',visibility:'encrypted'})];
  assert.deepEqual(defaultInlineParts(parts).map(p=>p.part_id),['new','answer','thinking']);
});
test('continuous blocks read Unicode independently and preserve the outline snapshot',async()=>{
  const a=part('a'),b=part('b',{kind:'reasoning'}),secret=part('secret',{visibility:'signature'});
  const pages=[outline([a,b,secret]),text('a','甲😀',0,false),text('b','一二三'),text('a','乙',2,true)];
  const controller=createDetailsController({api:{async read(){return pages.shift();}},contracts,cache:createCache(),origin:'http://localhost'});
  await controller.open(ref('st_a'));await controller.readDefault();
  assert.equal(controller.inlineText(a),'甲😀');assert.equal(controller.inlineText(b),'一二三');
  assert.equal(await controller.readInline(secret),false);assert.equal(pages.length,1);
  await controller.readInline(a,true);assert.equal(controller.inlineText(a),'甲😀乙');
  assert.equal(controller.snapshot().inlineParts[inlineId(a)].complete,true);controller.dispose();
});
test('a stale continuous block cannot reappear after selecting another request',async()=>{
  const pending=deferred(),a=part('a');let count=0;
  const controller=createDetailsController({api:{read(){count++;return count===1?Promise.resolve(outline([a])):count===2?pending.promise:Promise.resolve(envelope({step:{step_id:'st_b',source_id:source},parts:[],pending:false}));}},contracts,cache:createCache(),origin:'http://localhost'});
  await controller.open(ref('st_a'));const loading=controller.readInline(a);await controller.open(ref('st_b'));pending.resolve(text('a','旧正文'));await loading;
  assert.equal(controller.snapshot().ref.id,'st_b');assert.deepEqual(controller.snapshot().inlineParts,{});controller.dispose();
});
test('continuous paging retains prior content and reports a changed hash',async()=>{
  const a=part('a'),bad=text('a','乙',2,true);bad.data.content_hash='b'.repeat(64);
  const pages=[outline([a]),text('a','甲😀',0,false),bad];
  const controller=createDetailsController({api:{async read(){return pages.shift();}},contracts,cache:createCache(),origin:'http://localhost'});
  await controller.open(ref('st_a'));await controller.readInline(a);await controller.readInline(a,true);
  assert.equal(controller.inlineText(a),'甲😀');assert.equal(controller.snapshot().inlineParts[inlineId(a)].status,'error');controller.dispose();
});
for(const append of [false,true])test(`navigation restores an interrupted ${append?'continuation':'initial block'} as retryable`,async()=>{
  const a=part('a'),pending=deferred();let count=0;
  const pages=append?[outline([a]),text('a','甲😀',0,false),pending.promise,envelope({step:{step_id:'st_b',source_id:source},parts:[]}),text('a','乙',2,true)]:
    [outline([a]),pending.promise,envelope({step:{step_id:'st_b',source_id:source},parts:[]}),text('a','甲😀乙')];
  const controller=createDetailsController({api:{async read(){count++;return pages.shift();}},contracts,cache:createCache(),origin:'http://localhost'});
  await controller.open(ref('st_a'));if(append)await controller.readInline(a);
  const reading=controller.readInline(a,append),saved=controller.snapshot();await controller.open(ref('st_b'));
  pending.resolve(append?text('a','乙',2,true):text('a','甲😀乙'));await reading;
  assert.equal(controller.restore(saved),true);assert.equal(controller.snapshot().inlineParts[inlineId(a)].status,'cancelled');
  await controller.readInline(a,append);assert.equal(controller.inlineText(a),'甲😀乙');
  assert.equal(controller.snapshot().inlineParts[inlineId(a)].complete,true);assert.equal(count,append?5:4);controller.dispose();
});
test('continuous reading orders input before output and escapes recorded markup',()=>{
  const input=part('in',{direction:'request',role:'user',message_index:0,is_new_input:true}),output=part('out',{role:'assistant'}),secret=part('hidden',{kind:'reasoning',visibility:'encrypted'}),media=part('image',{kind:'media'});
  const page=outline([output,secret,media,input]);
  for(const language of ['zh','en','ja']){
    const html=renderContinuous({language,selected:ref('st_a'),cache:{get:()=>page},readers:{preview:{ref:ref('st_a'),outlineKey:'x',outlineStatus:'ready'}},controllers:{preview:{inlineText:p=>p.part_id==='in'?'<script>INPUT</script>':p.part_id==='out'?'OUTPUT':''}}},'preview',key=>ui(key,language));
    assert(html.indexOf('INPUT')<html.indexOf('OUTPUT'));assert(!html.includes('<script>'));assert(html.includes('&lt;script&gt;'));
    assert(html.includes(ui('visibility_encrypted',language)));assert(html.includes(ui('kind_media',language)));
  }
});
