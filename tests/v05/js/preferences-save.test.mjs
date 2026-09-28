import test from 'node:test';
import assert from 'node:assert/strict';
import {applyDisplay,createPreferenceSaver,observeSystemAppearance} from '../../../src/static/v05/services/preferences.mjs';
import {deferred} from './support.mjs';
const stateFor=()=>{const settings={revision:4,appearance:'light',language:'zh',scale:100,display:{density:'standard',text_size:16,columns:{requests:{order:['preview'],visible:['preview'],widths:{}}},layout:{list_fraction:.42,part_tree_width:208}},workspace:{last_source:'local',last_view:'requests',ranges_by_source:{}}};const state={settings,authorized:true,scope:{source:'local'},view:'requests'};applyDisplay(state,settings);return state;};

test('changes save immediately, serialize CAS revisions and retain edits made during a save',async()=>{
  const state=stateFor(),first=deferred(),seen=[],mirror=[];
  const saver=createPreferenceSaver({state,timezone:'UTC',mirror:{saveConfirmed:value=>mirror.push(value)},write:async(op,body)=>{seen.push(body);if(seen.length===1)await first.promise;return {data:{...state.settings,...body.changes,revision:body.expected_revision+1}};}});
  state.language='en';const done=saver.save();await Promise.resolve();assert.equal(seen.length,1);assert.equal(seen[0].expected_revision,4);
  state.scale=125;saver.save();state.appearance='dark';saver.save();first.resolve();assert.equal(await done,true);
  assert.equal(seen.length,2);assert.equal(seen[1].expected_revision,5);assert.equal(state.settings.revision,6);
  assert.equal(state.language,'en');assert.equal(state.scale,125);assert.equal(state.appearance,'dark');assert.equal(state.preferenceDirty,false);assert.equal(mirror.length,2);
});

test('a rejected save restores the newer confirmed configuration without overwriting it',async()=>{
  const state=stateFor(),errors=[];const newer={...structuredClone(state.settings),revision:9,language:'ja',appearance:'dark'};let writes=0;
  const saver=createPreferenceSaver({state,timezone:'UTC',write:async()=>{writes++;throw Object.assign(new Error('changed'),{code:'revision_conflict'});},read:async()=>({data:newer}),onError:error=>errors.push(error.code)});
  state.language='en';assert.equal(await saver.save(),false);assert.equal(writes,1);assert.equal(state.language,'ja');assert.equal(state.appearance,'dark');assert.equal(state.preferenceDirty,false);assert.deepEqual(errors,['revision_conflict']);
});

test('offline layout save retains the draft with explicit unsaved state and later retry can succeed',async()=>{
  const state=stateFor();let offline=true;
  const saver=createPreferenceSaver({state,timezone:'UTC',write:async(op,body)=>{if(offline)throw new Error('offline');return {data:{...state.settings,...body.changes,revision:5}};},read:async()=>{throw new Error('offline');}});
  state.scale=175;await saver.save();assert.equal(state.scale,175);assert.equal(state.preferenceError,true);assert.equal(state.preferenceDirty,true);offline=false;state.scale=125;await saver.save();assert.equal(state.settings.scale,125);assert.equal(state.preferenceDirty,false);
});

test('restore discards only unsaved display and workspace choices, without a write',async()=>{
  const state=stateFor();let restored=0;
  const saver=createPreferenceSaver({state,timezone:'UTC',write:async()=>{throw new Error('offline');},read:async()=>{throw new Error('offline');},restoreWorkspace:()=>restored++});
  state.scale=175;await saver.save();assert.equal(saver.restore(),true);assert.equal(state.scale,100);assert.equal(state.preferenceDirty,false);assert.equal(restored,1);
});

test('applied ranges save without body or search text, and readonly windows do not write',async()=>{
  const state=stateFor();let calls=0,body;
  const saver=createPreferenceSaver({state,timezone:'UTC',write:async(op,value)=>{body=value;calls++;return {data:{...state.settings,...value.changes,revision:5}};}});
  state.scope={source:'all',since:'2026-09-28T00:00:00Z',until:'2026-09-29T00:00:00Z',q:'private query'};await saver.save();assert.equal(body.changes.workspace.last_source,'all');assert.ok(!JSON.stringify(body).includes('private query'));
  state.authorized=false;state.language='ja';await saver.save();assert.equal(calls,1);assert.equal(state.preferenceDirty,false);saver.dispose();
});

test('system appearance reacts to operating system changes only in system mode',()=>{
  const listeners=new Map(),state={appearance:'system'};let calls=0;
  const dispose=observeSystemAppearance({matchMedia:()=>({addEventListener:(key,fn)=>listeners.set(key,fn),removeEventListener:key=>listeners.delete(key)})},state,()=>calls++);
  listeners.get('change')();state.appearance='light';listeners.get('change')();assert.equal(calls,1);dispose();assert.equal(listeners.size,0);
});
