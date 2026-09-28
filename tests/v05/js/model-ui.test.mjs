import test from 'node:test';
import assert from 'node:assert/strict';
import {characterSelection,modelRequest,profileDraft,profilesForSave} from '../../../src/static/v05/core/model-input.mjs';
import {createModelResultsController} from '../../../src/static/v05/services/model-results.mjs';
import {createCache} from '../../../src/static/v05/services/cache.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {renderModelReview,renderModelSettings} from '../../../src/static/v05/views/models-settings.mjs';
import {renderModelResults} from '../../../src/static/v05/views/model-results.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {guide,operation,object,envelope,deferred} from './support.mjs';
const hash='a'.repeat(64);

test('translation settings select a saved target independently of the interface language',()=>{
  const state={language:'ja',authorized:true,contracts:{has:()=>true},settings:{model_profiles:[],translation:{target_language:'en'}}};
  const html=renderModelSettings(state,key=>ui(key,'ja'));
  assert.match(html,/id="translation-language"/);
  assert.match(html,/<option value="en" selected>/);
});
const contracts=()=>createContracts(guide([
  operation('ui.model.results','GET','/api/ui/model/results/{id}',{params_schema:object({cursor:{type:'string'},limit:{type:'integer'},max_bytes:{type:'integer'}},[]),output_schema:{type:'object'}}),
  operation('ui.model.result.part','GET','/api/ui/model/results/{id}/parts/{part}',{params_schema:object({sha256:{type:'string'},offset_chars:{type:'integer'},length_chars:{type:'integer'}},['sha256']),output_schema:{type:'object'}}),
]));
test('model input binds a complete source hash and Unicode range rather than loaded preview length',()=>{
  const reader={ref:{id:'source-step'},part:{part_id:'part',field:'content'},totalChars:1000000,readChars:12,contentHash:hash};
  assert.equal(modelRequest(reader).characters,1000000);
  const selected=modelRequest(reader,{range:{offset_chars:2,length_chars:3}});assert.equal(selected.part_ref.text_sha256,hash);assert.equal(selected.characters,3);assert.equal(selected.part_ref.field,'content');
  const range={startContainer:{},endContainer:{},startOffset:3,toString:()=> 'β',cloneRange:()=>({selectNodeContents(){},setEnd(){},toString:()=> '甲😀'})};
  assert.deepEqual(characterSelection({textContent:'甲😀β',contains:()=>true},{rangeCount:1,isCollapsed:false,getRangeAt:()=>range},'甲😀β'),{offset_chars:2,length_chars:1});
  assert.throws(()=>characterSelection({textContent:'changed',contains:()=>true},{rangeCount:1,isCollapsed:false,getRangeAt:()=>range},'甲😀β'));
  const snapshot=modelRequest({total:10,part:{part_id:'original-part',section_id:'0',field:'content',content_hash:hash}},{promptSnapshotId:'snapshot'});assert.equal(snapshot.part_ref.part_id,'original-part');assert.equal(snapshot.part_ref.prompt_snapshot_id,'snapshot');
});
test('model setting edits retain unrelated secrets and never send display-only configured flags',()=>{
  const saved={profile_id:'one',name:'saved',protocol:'messages',model:'model',base_url:'https://example.invalid',chunk_chars:4000,concurrency:1,configured:true};
  const draft=profileDraft(saved);assert.equal(draft.secret,'');assert.equal(Object.hasOwn(draft,'configured'),false);
  const values=profilesForSave([saved],{...profileDraft(null,{uuid:()=> 'two'}),secret_action:'replace',secret:'test-only-secret'});assert.equal(values[0].secret_action,'keep');assert.equal(Object.hasOwn(values[0],'secret'),false);assert.equal(values[1].secret,'test-only-secret');
  assert.deepEqual(profilesForSave([saved],draft,{remove:true}),[]);
});
test('connection testing uses an explicit accessible page dialog and never displays its secret',()=>{
  for(const language of ['zh','en','ja']){
    const html=renderModelReview({modelReview:{mode:'test',model:'<synthetic>',base_url:'http://127.0.0.1:5150',body:{draft_override:{secret:'never-render-this'}},submitting:true}},key=>ui(key,language));
    assert.ok(html.includes('role="dialog"'));assert.ok(html.includes('aria-modal="true"'));assert.ok(html.includes('type="submit" class="primary" disabled'));
    assert.ok(html.includes('&lt;synthetic&gt;'));assert.ok(!html.includes('never-render-this'));assert.ok(html.includes('model-review-close'));
  }
});
test('model result output verifies hash, Unicode continuation and fixed metadata snapshot',async()=>{
  let wrong=false;const registry=contracts(),cache=createCache();
  const api={async read(operation,options){if(operation==='ui.model.results')return envelope({result:{job_id:'job',revision:1,completeness:'incomplete'},snapshot_id:options.params.cursor&&wrong?'changed':'frozen',segments:options.params.cursor?[]:[{part_no:0,output_hash:hash,read_link:`/api/ui/model/results/job/parts/0?sha256=${hash}`}],next:options.params.cursor?null:'/api/ui/model/results/job?cursor=next',truncated:!options.params.cursor});const offset=options.params.offset_chars||0;return envelope({text:offset?'丙':'甲😀',offset_chars:offset,length_chars:offset?1:2,total_chars:3,sha256:hash,next_offset_chars:offset?null:2});}};
  const controller=createModelResultsController({api,contracts:registry,cache,origin:'http://localhost:5150'});await controller.open('job');await controller.select(0);assert.equal(controller.snapshot().chars,2);await controller.more();assert.equal(controller.text(),'甲😀丙');assert.equal(controller.snapshot().nextOffset,null);
  wrong=true;await controller.open('job',{append:true});assert.equal(controller.snapshot().status,'error');assert.equal(controller.snapshot().data.snapshot_id,'frozen');controller.dispose();cache.clear();
});
test('late model result cannot overwrite a newer job, and three languages escape all model content',async()=>{
  const registry=contracts(),pending=deferred();const controller=createModelResultsController({api:{read:(_,options)=>options.path.id==='old'?pending.promise:Promise.resolve(envelope({result:{job_id:'new',revision:1},snapshot_id:'two',segments:[],next:null,truncated:false}))},contracts:registry,cache:createCache(),origin:'http://localhost:5150'});
  const old=controller.open('old');await controller.open('new');pending.resolve(envelope({result:{job_id:'old'},snapshot_id:'one',segments:[],next:null,truncated:false}));await old;assert.equal(controller.snapshot().jobId,'new');controller.dispose();
  const profile={profile_id:'id',name:'<script>',model:'<script>',base_url:'https://example.invalid',protocol:'messages',chunk_chars:4000};
  for(const language of ['zh','en','ja']){const state={language,authorized:true,contracts:registry,settings:{model_profiles:[profile]},modelDraft:profileDraft(profile),modelReview:{mode:'translate',profile_id:'id',input:{selected:true,characters:2,total:5},chunk_chars:4000,target_language:'zh'},modelResults:{status:'ready',jobId:'job',data:{result:{...profile,mode:'translate',total_chars:5,completeness:'incomplete',source_hash:hash},segments:[],next:null},selected:null}};const t=key=>ui(key,language);for(const render of [renderModelSettings,renderModelReview,renderModelResults]){const html=render(state,t);assert.ok(!html.includes('<script>'));assert.ok(html.includes('&lt;script&gt;'));assert.ok(!html.includes('undefined'));}}
});
