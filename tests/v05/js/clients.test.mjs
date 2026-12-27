import test from 'node:test';
import assert from 'node:assert/strict';
import {createClientsController} from '../../../src/static/v05/services/clients.mjs';
import {clientDraft,clientProfile} from '../../../src/static/v05/core/client-input.mjs';
import {renderClients} from '../../../src/static/v05/views/clients.mjs';
import {hasUnsavedChanges} from '../../../src/static/v05/core/drafts.mjs';
import {analysisStatus} from '../../../src/static/v05/views/analysis.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {deferred,envelope} from './support.mjs';
const profile={profile_id:'p',client:'claude',executable_id:'program',cwd_token:'directory',client_profile:null,argv:[],capture:true,upstreams:{}};
const list={items:[{client:'claude',version:'verified',executable_id:'program',installed:true,verified:true}],profiles:[profile],launches:[]};
const interrupted={plan_id:'attempt-id',client:'dsh',recorded_at:'2026-12-01T12:30:08.000000+00:00',
  state:'outcome_unknown',blocked:null,revision:'a'.repeat(64)};
test('interrupted launch cleanup requires a current, explicit and single confirmation',async()=>{
  let items=[interrupted];const calls=[],pending=deferred();
  const {controller}=setup({api:{read:async op=>envelope(op==='clients.list'?list:{items:op==='ui.clients.interrupted'?items:[]})},
    write:async(op,body)=>{calls.push({op,body});return pending.promise;}});
  await controller.load();controller.reviewCleanup(interrupted.plan_id);
  controller.dismiss();await controller.cleanup();assert.equal(calls.length,0);
  controller.reviewCleanup(interrupted.plan_id);
  items=[{...interrupted,revision:'b'.repeat(64)}];
  await controller.loadInterrupted();await controller.cleanup();
  assert.equal(calls.length,0);assert.equal(controller.snapshot().error.code,'config_changed');
  controller.reviewCleanup(interrupted.plan_id);
  const action=controller.cleanup();await controller.cleanup();controller.dismiss();
  assert.equal(controller.snapshot().review.kind,'cleanup');
  assert.deepEqual(calls,[{op:'ui.clients.cleanup',body:{plan_id:'attempt-id',expected_revision:items[0].revision,confirmed_exited:true}}]);
  items=[];pending.resolve(envelope({status:'cleaned'}));await action;
  assert.equal(controller.snapshot().review,null);assert.equal(controller.snapshot().interrupted.length,0);
  assert.equal(controller.snapshot().result.data.status,'cleaned');controller.dispose();
});
test('unknown launch is refreshed without retry, blocked actions stay hidden and a refused cleanup refreshes state',async()=>{
  const calls=[];let blocked='active_line';
  const {controller}=setup({api:{read:async op=>envelope(op==='clients.list'?list:{items:op==='ui.clients.interrupted'?[{...interrupted,blocked}]:[]})},
    write:async op=>{calls.push(op);if(op==='ui.clients.prepare')return envelope({plan_id:'attempt-id',expires_at:9999999999});
      if(op==='ui.clients.start')throw Object.assign(new Error(),{code:'outcome_unknown'});
      blocked='files_changed';throw Object.assign(new Error(),{code:'config_changed'});}});
  await controller.prepare('p');await controller.start();await controller.start();
  assert.equal(controller.snapshot().error.code,'outcome_unknown');
  controller.reviewCleanup('attempt-id');assert.equal(controller.snapshot().review,null);
  blocked=null;await controller.loadInterrupted();controller.reviewCleanup('attempt-id');await controller.cleanup();
  assert.deepEqual(calls,['ui.clients.prepare','ui.clients.start','ui.clients.cleanup']);
  assert.equal(controller.snapshot().review,null);assert.equal(controller.snapshot().error.code,'config_changed');
  assert.equal(controller.snapshot().interrupted[0].blocked,'files_changed');
  controller.dispose();
});
test('interrupted files appear only in authorized windows, with no cleanup offer for a busy or changed target',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language);
    const clients={...list,profiles:[],interrupted:[interrupted],review:{kind:'cleanup',item:interrupted}};
    const state={language,authorized:true,clients,contracts:{has:()=>true}};
    const html=renderClients(state,t);
    for(const key of ['client_unknown_launch','client_cleanup','client_cleanup_review','client_cleanup_confirm'])
      assert.ok(html.includes(t(key)));
    assert.ok(!html.includes('undefined')&&!html.includes(interrupted.revision));
    assert.ok(!renderClients({...state,authorized:false},t).includes('client-cleanup'));
    for(const blocked of ['active_line','files_changed']){
      const page=renderClients({...state,clients:{...clients,review:null,interrupted:[{...interrupted,blocked}]}},t);
      assert.ok(!page.includes('client-cleanup-review'));
      assert.ok(page.includes(t(blocked==='active_line'?'client_cleanup_active':'client_cleanup_changed')));
    }
  }
});
function setup(extra={}){let settings={revision:1,client_profiles:[profile]},runtime={runtime_revision:8,recording_sessions:[]};const writes=[];const contracts={has:()=>true};const api={read:async op=>envelope(op==='clients.list'?list:op==='ui.directories.list'?{items:[]}:{})};const controller=createClientsController({contracts,api,write:async(op,body,path)=>{writes.push({op,body,path});if(op==='ui.clients.prepare')return envelope({plan_id:'plan',expires_at:9999999999});if(op==='ui.clients.start')throw Object.assign(new Error('changed'),{code:'runtime_changed'});return envelope({...settings,revision:2,client_profiles:body.changes.client_profiles});},getSettings:()=>settings,onSettings:value=>{settings=value;},getRuntime:()=>runtime,readRuntime:async()=>runtime,...extra});return {controller,writes,getSettings:()=>settings,setRuntime:value=>{runtime=value;}};}
test('client profiles expose only registered identities and array arguments, preserving route query equals',()=>{
  const draft=clientDraft(profile);draft.resume='session & test';draft.continue=true;draft.upstreams_text='entry:provider=https://example.invalid/v1?a=b';const value=clientProfile(draft);assert.deepEqual(value.argv,['--continue','--resume','session & test']);assert.equal(value.upstreams['entry:provider'],'https://example.invalid/v1?a=b');assert.equal(Object.hasOwn(value,'command'),false);draft.upstreams_text+='\nentry:provider=https://other.invalid';assert.throws(()=>clientProfile(draft));assert.equal(hasUnsavedChanges({clients:{dirty:true}}),true);
});
test('launch review freezes runtime revision and conflicts never silently retry with a new revision',async()=>{
  let refreshes=0;
  const {controller,writes,setRuntime}=setup({refreshLines:()=>refreshes++});await controller.load();await controller.prepare('p');assert.equal(controller.snapshot().review.revision,8);setRuntime({runtime_revision:9,recording_sessions:[]});await controller.start();assert.equal(writes.filter(row=>row.op==='ui.clients.start').length,1);assert.equal(writes.at(-1).body.expected_runtime_revision,8);assert.equal(controller.snapshot().review.kind,'start');assert.equal(controller.snapshot().error.code,'runtime_changed');controller.dispose();
  assert.equal(refreshes,0);
});

test('client preparation surfaces real configuration failures directly without a version gate',async()=>{
  const calls=[];
  const fixture=setup({write:async(op,body)=>{calls.push({op,body});throw Object.assign(new Error('invalid'),{code:'client_config_invalid'});}});
  const controller=fixture.controller;
  await controller.prepare('saved-profile');
  assert.equal(controller.snapshot().review,null);
  assert.equal(controller.snapshot().error.code,'client_config_invalid');
  assert.deepEqual(calls,[{op:'ui.clients.prepare',body:{profile_id:'saved-profile'}}]);
  controller.dispose();
});

test('launch result follows fresh server verification rather than retaining waiting forever',async()=>{
  let refreshes=0;
  const {controller}=setup({refreshLines:()=>refreshes++,api:{read:async op=>envelope(op==='clients.list'?{...list,launches:[{launch_id:'launch',state:'running_no_traffic'}]}:{items:[]})},
    write:async op=>envelope(op==='ui.clients.prepare'?{plan_id:'p',expires_at:9999999999}:{launch_id:'launch',state:'running_unobserved'})});
  await controller.prepare('p');await controller.start();
  assert.equal(controller.snapshot().result.data.state,'running_no_traffic');
  assert.equal(refreshes,1);
  controller.dispose();
});
test('Mac launchers cannot prove exit, even after traffic is matched, and only active routes need release',()=>{
  const launch={client:'claude',client_version:'one',state:'running_observed',pid:37,exit_code:null,launch_id:'started',line_ids:['one']};
  const active={origin_kind:'launch',line_id:'one',state:'active'};
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language);
    function render(platform,route,item=launch,authorized=true){
      const clients={...list,items:[{...list.items[0],platform}],profiles:[],launches:[item]};
      return renderClients({clients,authorized,connections:{lines:[route]},contracts:{has:()=>true}},t);
    }
    const mac=render('darwin',active);
    assert.ok(mac.includes(t('client_launcher_pid')+' 37'));
    const hint=t('client_release_after_exit');
    assert.ok(mac.includes(hint));
    assert.ok(render('darwin',active,{...launch,state:'running_identity_unknown'}).includes(hint));
    for(const other of [{...active,line_id:'other'},{...active,state:'released'},{...active,origin_kind:'manual'}])
      assert.ok(!render('darwin',other).includes(hint));
    for(const state of ['prepared','failed','exited'])
      assert.ok(!render('darwin',active,{...launch,state}).includes(hint));
    assert.ok(!render('darwin',active,launch,false).includes(hint));
    const windows=render('win32',active);
    assert.ok(!windows.includes(hint)&&!windows.includes(t('client_launcher_pid'))&&windows.includes('PID 37'));
  }
});
test('editing while save is in flight retains the newer draft and native directory cancellation is a no-op',async()=>{
  const wait=deferred(),fixture=setup({write:()=>wait.promise,native:()=>({choose_directory:async()=>null})}),{controller}=fixture;await controller.load();controller.edit('p');controller.change('resume','first');const saving=controller.save();controller.change('resume','newer');wait.resolve(envelope({revision:2,client_profiles:[{...profile,argv:['--resume','first']}]}));await saving;assert.equal(controller.snapshot().draft.resume,'newer');assert.equal(controller.snapshot().dirty,true);const before=controller.snapshot();await controller.chooseDirectory();assert.equal(controller.snapshot(),before);controller.dispose();
});
test('configuration restore uses the selected historical object and health revision, never a typed URL',async()=>{
  const writes=[];const {controller,setRuntime}=setup({api:{read:async op=>envelope(op==='clients.health'?{client:'claude',observed_config_revision:'a'.repeat(64)}:{items:[{history_id:'history',upstream_host:'synthetic.invalid',fields:['ANTHROPIC_BASE_URL']}]})},write:async(op,body,path)=>{writes.push({op,body,path});return envelope({status:'restored',requires_restart:true,changed_fields:['ANTHROPIC_BASE_URL']});}});await controller.health('claude');await controller.history('claude');controller.reviewRestore('history');setRuntime({recording_sessions:[{}]});await assert.rejects(controller.restore(),{code:'recording_active'});assert.equal(writes.length,0);setRuntime({recording_sessions:[]});await controller.restore();assert.deepEqual(writes[0],{op:'clients.restore',body:{history_id:'history',expected_revision:'a'.repeat(64)},path:{name:'claude'}});controller.dispose();
});
test('client review and health are escaped, localized and read-only capabilities stay explicit',()=>{
  const malicious='<img onerror=x>',draft=clientDraft({...profile,client_profile:malicious}),contracts={has:()=>true,get:()=>({spec:{input_schema:{properties:{changes:{properties:{client_profiles:{items:{properties:{client:{enum:['claude','opencode','dsh']}}}}}}}}}})};
  for(const language of ['zh','en','ja'])for(const kind of ['start','restore','remove','discard']){const t=key=>ui(key,language),state={contracts,language,authorized:true,nativeDirectory:false,runtime:{recording_sessions:[]},clients:{...list,status:'ready',directories:[{cwd_token:'directory',label:malicious}],draft,dirty:true,busy:false,health:{client:'claude',status:'ready',data:{checked_at:'time',observed_config_revision:'hash',capability:'supported',findings:[{message_key:'authentication_not_verified',evidence_safe:{}}]}},history:{status:'ready',items:[]},review:kind==='start'?{kind,plan:{client:'claude',client_version:'one',upstream_summary:[malicious],warnings:[],expires_at:9999999999}}:kind==='restore'?{kind,item:{upstream_host:malicious,recorded_at:'time',fields:[]}}:{kind,client:malicious}}};const html=renderClients(state,t);assert.ok(!html.includes('<img'));assert.ok(html.includes('&lt;img'));assert.ok(!html.includes('undefined'));assert.ok(html.includes(t('client_directory_native')));assert.ok(html.includes(t('client_health_scope')));}
});
test('complete scan feedback never labels zero partial captures as incomplete and pending is localized',()=>{
  for(const language of ['zh','en','ja']){const t=key=>ui(key,language),page=envelope({});let html=analysisStatus({status:'ready',pages:[page]},'stats',t);assert.ok(html.includes(t('scan_complete')));assert.ok(!html.includes(t('scan_incomplete')));assert.ok(!html.includes('pending'));page.coverage.pending=1;page.coverage.complete=false;html=analysisStatus({status:'partial',pages:[page]},'stats',t);assert.ok(html.includes(t('pending_records')));assert.ok(html.includes(t('scan_incomplete')));}
});
