// No release network, executable download or real native replacement is used.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createUpdatesController,updateApplyGate} from '../../../src/static/v05/services/updates.mjs';
import {renderUpdates} from '../../../src/static/v05/views/updates.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {envelope,deferred} from './support.mjs';
const data={phase:'ready',current_version:'0.5.0',latest_version:'0.5.1',notes:'Synthetic <script>not executed</script>',release_page:'https://example.invalid/release',apply_reason:'',has_update:true,sha256_verified:true,can_apply:true,total_bytes:100,downloaded_bytes:100,asset_name:'synthetic.exe',download_id:'11111111-1111-4111-8111-111111111111',job_id:null,last_error:null};
const contracts={has:()=>true},idle={runtime_revision:8,recording_state:'idle',recording_sessions:[]};

test('update failures show the specific cause in the selected language',()=>{
  const expected={zh:'摘要不符',en:'checksum does not match',ja:'チェックサムが一致しません'};
  for(const language of ['zh','en','ja']){
    const html=renderUpdates({language,contracts,updates:{data:{...data,phase:'error',last_error:'integrity_failed',last_error_reason:'update_checksum_mismatch'},busy:false},jobs:[],authorized:true,runtime:idle,nativeUpdate:true},key=>ui(key,language));
    const error=html.match(/<p class="error">([\s\S]*?)<\/p>/)?.[1]||'';
    assert.ok(error.includes(expected[language]),error);
  }
});
test('failed recovery requires explicit acknowledgment review and offers manual recovery guidance',async()=>{
  const failed={...data,recovery_required:true,install_phase:'recovery_required',install_error:'update_backup_invalid'};
  const s=setup({api:{async read(){return envelope(failed);}}});await s.controller.load();
  s.controller.reviewRecovery();assert.equal(s.writes.length,0);
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language),html=renderUpdates({contracts,updates:s.controller.snapshot(),jobs:[],authorized:true,nativeUpdate:true,runtime:idle},t);
    assert.ok(html.includes(t('update_manual_recovery')));assert.match(html,/data-action="update-acknowledge"/);
  }
  await s.controller.acknowledge();assert.equal(s.writes[0].op,'ui.update.acknowledge');
  assert.deepEqual(s.writes[0].body,{expected_install_error:'update_backup_invalid'});
});
function setup(extra={}){const reads=[],writes=[],installs=[],watches=[];let runtime={...idle};const controller=createUpdatesController({contracts,api:{async read(op){reads.push(op);return envelope(data);}},write:async(op,body,path)=>{writes.push({op,body,path});return envelope({job_id:'job',operation_id:op,state:op==='ui.jobs.cancel'?'cancelling':'queued',cancellable:true,completed_units:0,total_units:100});},watchJob:(...args)=>watches.push(args),getRuntime:()=>runtime,readRuntime:async()=>runtime,native:()=>({install_update:async value=>{installs.push(value);return {ok:true};}}),...extra});return{controller,reads,writes,installs,watches,setRuntime:value=>{runtime=value;}};}

test('terminal cleanup failure can be reviewed and archived without claiming installation failed',async()=>{
  for(const phase of ['completed','rolled_back','aborted']){
    const pending={...data,recovery_required:true,install_phase:phase,install_error:'update_plan_missing',can_apply:false};
    assert.equal(updateApplyGate(pending,{native:true,runtime:idle}),'update_cleanup_required');
    const s=setup({api:{read:async()=>envelope(pending)}});await s.controller.load();
    await s.controller.check();await s.controller.download();assert.equal(s.writes.length,0);
    s.controller.reviewRecovery();
    for(const language of ['zh','en','ja']){
      const t=key=>ui(key,language),html=renderUpdates({contracts,updates:s.controller.snapshot(),jobs:[],authorized:true,nativeUpdate:true,runtime:idle},t);
      assert.ok(html.includes(t('update_cleanup_required')));assert.ok(html.includes(t('update_cleanup_notice')));
      assert.ok(!html.includes(t('update_manual_recovery')));assert.match(html,/data-action="update-acknowledge"/);
      assert.ok(html.includes(t('update_install_'+phase)));assert.ok(!html.includes('undefined'));
    }
    await s.controller.acknowledge();assert.deepEqual(s.writes[0].body,{expected_install_error:'update_plan_missing'});
  }
});

test('active installer cannot be archived through the recovery review',async()=>{
  const pending={...data,recovery_required:true,install_phase:'restoring_old',install_error:'synthetic_error'};
  const s=setup({api:{read:async()=>envelope(pending)}});await s.controller.load();s.controller.reviewRecovery();
  assert.ok(!s.controller.snapshot().recoveryReview);await s.controller.acknowledge();assert.equal(s.writes.length,0);
  const html=renderUpdates({contracts,updates:s.controller.snapshot(),jobs:[],authorized:true,nativeUpdate:true,runtime:idle},key=>ui(key,'zh'));
  assert.ok(!html.includes('data-action="update-acknowledge"'));assert.ok(!html.includes('data-action="update-recovery-review"'));
});
test('entering updates only reads local status; explicit check/download and cancel use registered jobs',async()=>{
  const s=setup();assert.deepEqual(s.reads,[]);assert.deepEqual(s.writes,[]);await s.controller.load();assert.deepEqual(s.reads,['ui.update.status']);assert.deepEqual(s.writes,[]);await s.controller.check();assert.equal(s.writes[0].op,'ui.update.check');assert.deepEqual(s.writes[0].body,{});await s.controller.check();assert.equal(s.writes.length,1);await s.controller.cancel();assert.equal(s.writes[1].op,'ui.jobs.cancel');assert.equal(s.controller.snapshot().job.state,'cancelling');assert.equal(s.installs.length,0);s.controller.dispose();
  const download=setup();await download.controller.load();await download.controller.download();assert.equal(download.writes[0].op,'ui.update.download');assert.equal(download.watches[0][0].state,'queued');
});
test('native replacement is blocked for unverified/source/browser/recording/unsaved states',()=>{
  const context={native:true,runtime:idle};assert.equal(updateApplyGate(data,context),null);
  for(const [change,extra,reason] of [[{sha256_verified:false},{},'update_not_verified'],[{apply_reason:'source_run'},{},'update_source_run'],[{can_apply:false},{},'update_cannot_apply'],[{},{native:false},'update_native_required'],[{},{runtime:{...idle,recording_sessions:[{}]}},'update_recording_block'],[{},{dirty:true},'update_unsaved_block']])assert.equal(updateApplyGate({...data,...change},{...context,...extra}),reason);
});
test('installation needs reviewed verified identity and exact runtime revision; conflict never calls native installer',async()=>{
  const s=setup();await s.controller.review();assert.equal(s.installs.length,0);assert.equal(s.controller.snapshot().review.expected_runtime_revision,8);s.setRuntime({...idle,runtime_revision:9});await s.controller.apply();assert.equal(s.installs.length,0);assert.equal(s.controller.snapshot().error.code,'revision_conflict');assert.equal(s.controller.snapshot().review,null);
  await s.controller.review();await s.controller.apply();assert.deepEqual(s.installs,[{download_id:data.download_id,expected_runtime_revision:9}]);assert.equal(s.controller.snapshot().applying,true);assert.equal(s.writes.length,0,'prepare/apply never sent by HTTP UI');
});
test('failed refresh cannot reuse a previously verified status for an install review',async()=>{
  let failed=false;const s=setup({api:{async read(){if(failed)throw Object.assign(Error('offline'),{code:'connection_unavailable'});return envelope(data);}}});await s.controller.load();failed=true;await s.controller.review();assert.equal(s.controller.snapshot().review,null);assert.equal(s.installs.length,0);
});
test('late update status cannot overwrite a fresh result and native failure remains visible',async()=>{
  const wait=deferred();let count=0;const s=setup({api:{read:()=>++count===1?wait.promise:Promise.resolve(envelope(data))},native:()=>({install_update:async()=>({ok:false,code:'busy',details:{reason:'active_forwarding'}})})});const old=s.controller.load();await s.controller.load();wait.resolve(envelope({...data,sha256_verified:false}));await old;assert.equal(s.controller.snapshot().data.sha256_verified,true);await s.controller.review();await s.controller.apply();assert.equal(s.controller.snapshot().error.reason,'active_forwarding');assert.equal(s.controller.snapshot().applying,false);
});
test('update view explains current/source-run/unverified states in three languages and escapes notes',()=>{
  for(const language of ['zh','en','ja']){const t=key=>ui(key,language),state={language,authorized:true,contracts,jobs:[],nativeUpdate:false,runtime:idle,updates:{data:{...data,phase:'checked',sha256_verified:false,has_update:false,apply_reason:'source_run'}}};const html=renderUpdates(state,t);assert.ok(html.includes(t('update_current_latest')));assert.ok(html.includes(t('update_source_run')));assert.ok(!html.includes('<script>'));assert.match(html,/data-action="update-review"[^>]*disabled/);assert.ok(!html.includes('undefined'));}
});

test('unfinished replacement explains recovery and blocks another download or apply',async()=>{
  const pending={...data,recovery_required:true,install_phase:'restoring_old',install_error:'synthetic_error'};
  assert.equal(updateApplyGate(pending,{native:true,runtime:idle}),'update_recovery_required');
  const s=setup({api:{read:async()=>envelope(pending)}});await s.controller.load();await s.controller.check();await s.controller.download();assert.equal(s.writes.length,0);
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language),html=renderUpdates({language,authorized:true,contracts,jobs:[],nativeUpdate:true,runtime:idle,updates:{data:pending}},t);
    assert.ok(html.includes(t('update_recovery_required')));assert.ok(html.includes('synthetic_error'));
    for(const action of ['update-check','update-download','update-review'])assert.match(html,new RegExp(`data-action="${action}"[^>]*disabled`));
  }
});
