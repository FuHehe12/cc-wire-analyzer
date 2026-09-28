import test from 'node:test';
import assert from 'node:assert/strict';
import {createJobWatcher} from '../../../src/static/v05/services/job-watch.mjs';

function setup() {
  const subscriptions=[],events=[];
  const poller={subscribe(key,options,observer){const record={key,options,observer,stopped:false};subscriptions.push(record);return()=>{record.stopped=true;};}};
  const watcher=createJobWatcher({poller,read:async()=>{},onJob:job=>events.push(job.state),onError:error=>events.push(error.code),onTerminalFailure:job=>events.push(`terminal:${job.state}`)});
  return {watcher,subscriptions,events};
}
test('refreshing a pending query retains both continuations with one polling subscription',async()=>{
  const {watcher,subscriptions}=setup(),finished=[];
  watcher.watch({job_id:'j',state:'running'},job=>finished.push(`old:${job.state}`));
  watcher.watch({job_id:'j',state:'running'},job=>finished.push(`new:${job.state}`));
  assert.equal(subscriptions.length,1);
  subscriptions[0].observer.received({data:{job_id:'j',state:'succeeded'}});
  await Promise.resolve();assert.deepEqual(finished,['old:succeeded','new:succeeded']);assert.ok(subscriptions[0].stopped);
});
test('failed and cancelled preparation releases every waiting query and permits a fresh observer',async()=>{
  for(const state of ['failed','cancelled']){
    const {watcher,subscriptions,events}=setup(),failed=[];
    watcher.watch({job_id:'j',state:'running'},()=>assert.fail(),job=>failed.push(job.state));
    watcher.watch({job_id:'j',state:'running'},()=>assert.fail(),job=>failed.push(job.state));
    subscriptions[0].observer.received({data:{job_id:'j',state}});
    await Promise.resolve();assert.deepEqual(failed,[state,state]);assert.ok(events.includes(`terminal:${state}`));
    watcher.watch({job_id:'j',state:'running'});assert.equal(subscriptions.length,2);
  }
});
test('fatal polling errors release subscription; transient errors may still recover',async()=>{
  const {watcher,subscriptions}=setup(),finished=[],errors=[];
  watcher.watch({job_id:'j',state:'running'},job=>finished.push(job.state),error=>errors.push(error.code));
  subscriptions[0].observer.failed({code:'network_error'});await Promise.resolve();assert.equal(subscriptions[0].stopped,false);
  subscriptions[0].observer.received({data:{job_id:'j',state:'succeeded'}});await Promise.resolve();assert.deepEqual(finished,['succeeded']);
  watcher.watch({job_id:'j',state:'running'},()=>{},error=>errors.push(error.code));
  subscriptions[1].observer.failed({code:'contract_invalid'});await Promise.resolve();assert.ok(subscriptions[1].stopped);assert.deepEqual(errors,['network_error','contract_invalid']);
  watcher.watch({job_id:'j',state:'running'});assert.equal(subscriptions.length,3);watcher.dispose();assert.ok(subscriptions[2].stopped);
});
