// Synthetic control state only; no client configuration or network.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createConnectionsController} from '../../../src/static/v05/services/connections.mjs';

function setup(conflict=false) {
  let runtime={runtime_revision:7,recording_state:'recording'};
  let recorded=true;const calls=[];const errors=[];
  const model=createConnectionsController({
    api:{async read(){calls.push('read-lines');return {data:{items:[{line_id:'one',capture_enabled:recorded,control_session_id:recorded?'owner':null}]}};}},
    contracts:{has:()=>true},getSettings:()=>({recording:{}}),onSettings:()=>{},getRuntime:()=>runtime,
    readRuntime:async()=>{calls.push('read-runtime');runtime={runtime_revision:8,recording_state:recorded?'recording':'stopped'};return runtime;},
    write:async(op,body)=>{calls.push({op,body});if(conflict)throw Object.assign(Error('Changed'),{code:'revision_conflict'});recorded=false;return {data:{runtime_revision:8,recording_state:'stopped'}};},
    review:async()=>true,onError:error=>errors.push(error.code)
  });return {model,calls,errors,runtime:()=>runtime};
}

test('global stop refreshes route ownership with the top-level runtime',async()=>{
  const {model,calls,runtime}=setup();await model.load();calls.length=0;
  assert.equal(model.snapshot().lines[0].capture_enabled,true);
  const result=await model.stopAll(7);
  assert.ok(result);assert.equal(runtime().recording_state,'stopped');
  assert.equal(model.snapshot().lines[0].capture_enabled,false);
  assert.equal(model.snapshot().lines[0].control_session_id,null);
  assert.deepEqual(calls[0],{op:'recording.stop',body:{expected_runtime_revision:7}});
  assert.ok(calls.includes('read-lines'));assert.ok(calls.includes('read-runtime'));model.dispose();
});

test('global stop conflict retains ownership and never replays the mutation',async()=>{
  const {model,calls,errors,runtime}=setup(true);await model.load();calls.length=0;
  assert.equal(await model.stopAll(7),undefined);
  assert.equal(model.snapshot().lines[0].capture_enabled,true);
  assert.equal(runtime().recording_state,'recording');assert.equal(model.snapshot().busy,false);
  assert.deepEqual(errors,['revision_conflict']);assert.equal(calls.length,1);model.dispose();
});
