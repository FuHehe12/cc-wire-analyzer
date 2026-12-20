import test from 'node:test';
import assert from 'node:assert/strict';
import {loadUiBootstrap} from '../../../src/static/v05/services/bootstrap.mjs';
import {hasUnsavedChanges,installUnsavedFlag} from '../../../src/static/v05/core/drafts.mjs';

const session={ui_token:'isolated-ui-token',control_session_id:'isolated-controller'};
function host(search='') {const value=new EventTarget();value.location={search};return value;}
test('ordinary browser is immediately read-only and injected test session is consumed',async()=>{
  const browser=host();assert.equal(await loadUiBootstrap({host:browser}),null);
  browser.__CCWA_BOOTSTRAP__=session;assert.deepEqual(await loadUiBootstrap({host:browser}),session);
  assert.equal(Object.hasOwn(browser,'__CCWA_BOOTSTRAP__'),false);
});
test('desktop waits for ready, handles repeated events once, and reuses native bridge on reload',async()=>{
  const desktop=host('?desktop=1');let calls=0;
  const result=loadUiBootstrap({host:desktop});
  desktop.pywebview={api:{bootstrap:()=>{calls++;return session;}}};
  desktop.dispatchEvent(new Event('pywebviewready'));desktop.dispatchEvent(new Event('pywebviewready'));
  assert.deepEqual(await result,session);assert.equal(calls,1);
  assert.deepEqual(await loadUiBootstrap({host:desktop}),session);assert.equal(calls,2);
});
test('desktop refuses missing/malformed bridge without silent authorization fallback',async()=>{
  await assert.rejects(loadUiBootstrap({host:host('?desktop=1'),timeoutMs:5}),/did not become ready/);
  const desktop=host();desktop.pywebview={api:{bootstrap:async()=>({ui_token:'bad\nheader'})}};
  await assert.rejects(loadUiBootstrap({host:desktop}),/Invalid desktop session/);
  desktop.pywebview.api.bootstrap=async()=>{throw new Error('secret native cause');};
  await assert.rejects(loadUiBootstrap({host:desktop}),error=>!error.message.includes('secret')&&/refused/.test(error.message));
});
test('a desktop without generated functions exchanges one-use requests and never shares payloads in window state',async()=>{
  const desktop=host('?desktop=1'), signals=[];
  const result=loadUiBootstrap({host:desktop,timeoutMs:500});
  const state=new Proxy({}, {set(target,key,value){signals.push(value);return Reflect.set(target,key,value);}});
  desktop.pywebview={api:{},state};
  desktop.dispatchEvent(new Event('pywebviewready'));
  const {api,ccwa}=desktop.pywebview;
  await Promise.resolve();
  assert.equal(signals.length,1);
  assert.deepEqual(JSON.parse(ccwa.take(signals[0])),['bootstrap']);
  assert.equal(ccwa.take(signals[0]),null);
  ccwa.reply(signals[0],true,session);
  assert.deepEqual(await result,session);
  const args={sink_id:'opaque',offset:0,bytes_base64:'c2FtcGxl'};
  const write=api.save_write(args),choose=api.choose_directory();
  const [,first,second]=signals;
  assert.notEqual(first,second);
  assert.deepEqual(JSON.parse(ccwa.take(second)),['choose_directory']);
  assert.deepEqual(JSON.parse(ccwa.take(first)),['save_write',args]);
  ccwa.reply(second,true,null);
  ccwa.reply(first,true,{offset:6});
  assert.deepEqual(await Promise.all([write,choose]),[{offset:6},null]);
  assert.deepEqual(Object.keys(state),['ccwaRequest']);
  assert.equal(state.ccwaRequest,second);
  assert.match(second,/^[a-f0-9-]{36}$/);
  const save=api.save_begin({filename:'sample'});
  ccwa.take(signals[3]);
  ccwa.reply(signals[3],false,null);
  await assert.rejects(save,/Native/);
});
test('ordinary browser cannot start a native session from a state object',async()=>{
  const browser=host();
  browser.pywebview={api:{},state:{}};
  assert.equal(await loadUiBootstrap({host:browser}),null);
  assert.deepEqual(browser.pywebview.api,{});
});
test('native closing reads one live boolean and cannot overwrite the derived dirty flag',()=>{
  const saved={prompt_snapshot_id:'one',name:'Sample',note:'',tags:['a']};
  const state={preferenceDirty:false,upstreamDraft:'',snapshots:{detail:{data:{snapshot:saved}}},snapshotDraft:{id:'one',name:'Sample',note:'',tags:'a'}};
  const window={};installUnsavedFlag(window,()=>state);assert.equal(window.__CCWA_HAS_UNSAVED_CHANGES__,false);
  state.snapshotDraft.note='edited';assert.equal(window.__CCWA_HAS_UNSAVED_CHANGES__,true);
  state.snapshotDraft.note='';state.upstreamDraft='https://example.invalid';assert.equal(hasUnsavedChanges(state),true);
  state.upstreamDraft='';state.preferenceDirty=true;assert.equal(hasUnsavedChanges(state),true);
  assert.throws(()=>{window.__CCWA_HAS_UNSAVED_CHANGES__=false;},TypeError);
});
