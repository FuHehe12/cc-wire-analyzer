import test from 'node:test';
import assert from 'node:assert/strict';
import {createSnapshotsController} from '../../../src/static/v05/services/snapshots.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {createCache} from '../../../src/static/v05/services/cache.mjs';
import {partLabel,preferredPart,visibleParts} from '../../../src/static/v05/views/parts.mjs';
import {guide,operation,object,envelope,deferred} from './support.mjs';
const registry=createContracts(guide(['list','get','part'].map(name=>operation(`snapshots.${name}`,'GET',name==='list'?'/api/snapshots':name==='get'?'/api/snapshots/{id}':'/api/snapshots/{id}/parts/{part}',{params_schema:object({cursor:{type:'string'}},[]),output_schema:{type:'object'}}))));
const section={section_id:'0',part_id:'text',field:'content',unicode_chars:3,content_hash:'a'.repeat(64)};
const detail=id=>envelope({snapshot:{prompt_snapshot_id:id,name:'Synthetic',note:'',tags:[]},sections:[section]});
const text=(value,offset,last)=>{const page=envelope({text:value,offset_chars:offset,length_chars:[...value].length,total_chars:3,truncated:!last,next_offset_chars:last?null:2});if(!last)page.next.page='/api/snapshots/a/parts/0?cursor=next';return page;};
test('mutation invalidates an in-flight empty snapshot list before its refreshed result',async()=>{
  const pending=deferred();let count=0;
  const controller=createSnapshotsController({api:{read:()=>++count===1?pending.promise:Promise.resolve(envelope({items:[{prompt_snapshot_id:'saved'}]}))},contracts:registry,cache:createCache(),origin:'http://localhost'});
  const old=controller.list();controller.invalidateList();await controller.list();pending.resolve(envelope({items:[]}));await old;
  assert.equal(controller.snapshot().items[0].prompt_snapshot_id,'saved');assert.equal(controller.snapshot().status,'ready');controller.dispose();
});
test('snapshot content preserves Unicode paging and rejects copy-full before completion',async()=>{
  const pages=[detail('a'),text('甲😀',0,false),text('乙',2,true)],cache=createCache();
  const controller=createSnapshotsController({api:{async read(){return pages.shift();}},contracts:registry,cache,origin:'http://localhost:5150'});
  await controller.open('a');await controller.select('0');assert.equal(controller.text(),'甲😀');assert.throws(()=>controller.text({complete:true}));await controller.more();assert.equal(controller.text({complete:true}),'甲😀乙');controller.dispose();cache.clear();assert.equal(cache.stats().entries,0);
});
test('late snapshot metadata cannot replace current object and hostile continuation cannot rebind it',async()=>{
  const pending=deferred();let calls=0;
  const controller=createSnapshotsController({api:{read(){return ++calls===1?pending.promise:Promise.resolve(detail('b'));}},contracts:registry,cache:createCache(),origin:'http://localhost:5150'});
  const first=controller.open('a');await controller.open('b');pending.resolve(detail('a'));await first;assert.equal(controller.snapshot().detail.data.snapshot.prompt_snapshot_id,'b');controller.dispose();
  const part=text('甲😀',0,false);part.next.page='/api/snapshots/other/parts/0?cursor=next';const pages=[detail('a'),part];
  const reader=createSnapshotsController({api:{async read(){return pages.shift();}},contracts:registry,cache:createCache(),origin:'http://localhost:5150'});await reader.open('a');await reader.select('0');await assert.rejects(reader.more(),{code:'contract_invalid'});reader.dispose();
});
test('message directory distinguishes roles, named parameters and latest input without guessing missing roles',()=>{
  const parts=[{part_id:'p',kind:'parameter',group:'parameters',name:'model',field:'value',unicode_chars:5,utf8_bytes:5},{part_id:'old',kind:'text',field:'content',role:'user',message_index:0,ordinal:0,preview:'Old synthetic input',unicode_chars:2,utf8_bytes:2},{part_id:'new',kind:'text',field:'content',role:'user',direction:'request',message_index:8,ordinal:0,is_new_input:true,preview:'New synthetic input',unicode_chars:2,utf8_bytes:2}];
  assert.equal(preferredPart(parts).part_id,'new');assert.match(partLabel(parts[0],'zh').identity,/model/);assert.match(partLabel(parts[2],'zh').identity,/用户.*#9/);assert.equal(visibleParts(parts,'new synthetic','en').length,1);
  assert.ok(!partLabel({...parts[0],role:null},'zh').identity.includes('用户'));
});
