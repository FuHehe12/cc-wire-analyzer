import test from 'node:test';
import assert from 'node:assert/strict';
import {stopRecording} from '../../../src/static/v05/services/recording-stop.mjs';
import {appendSessionPage} from '../../../src/static/v05/services/session-pages.mjs';

test('successful recording stop preserves an unrelated failure and any later failure',async()=>{
  const previous=Object.assign(new Error('Save failed'),{operationId:'ui.config.save'});
  const state={authorized:true,runtime:{runtime_revision:7},errorObject:previous,error:'Save failed',recovery:{kind:'open_settings'},
    connectionsController:{stopAll:async()=>({data:{}})}};
  const run=()=>stopRecording(state,{review:async()=>true,t:key=>key,render:()=>{}});
  await run();assert.equal(state.errorObject,previous);assert.equal(state.error,'Save failed');
  const newer=new Error('Later failure');
  state.connectionsController.stopAll=async()=>{state.errorObject=newer;state.error='Later failure';return {data:{}};};
  await run();assert.equal(state.errorObject,newer);assert.equal(state.error,'Later failure');
});

test('successful repeated stop clears only the prior error from that recording operation',async()=>{
  const state={authorized:true,runtime:{runtime_revision:9},errorObject:Object.assign(new Error('Conflict'),{operationId:'recording.stop'}),
    error:'Conflict',recovery:{kind:'refresh_state'},connectionsController:{stopAll:async revision=>{assert.equal(revision,9);return {data:{}};}}};
  await stopRecording(state,{review:async()=>true,t:key=>key,render:()=>{}});
  assert.equal(state.error,null);assert.equal(state.errorObject,null);assert.equal(state.recovery,null);
});

const page=(turns,ids,next)=>({snapshot_id:'fixed',as_of:'now',data:{session:{session_id:'s',source_id:'source'},turns,unresolved_step_ids:ids},next:{page:next}});
test('continuing a session retains unresolved records across pages with and without turns',()=>{
  const first=page([{turn_id:'t1'}],['a'],'next');
  const second=appendSessionPage(first,page([],['b','c'],'last'));
  const last=appendSessionPage(second,page([],['d'],null));
  assert.deepEqual(last.data.turns,[{turn_id:'t1'}]);
  assert.deepEqual(last.data.unresolved_step_ids,['a','b','c','d']);
  assert.equal(last.next.page,null);
  assert.throws(()=>appendSessionPage(first,{...page([],[],null),snapshot_id:'changed'}));
});
