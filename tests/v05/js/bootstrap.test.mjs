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
test('native closing reads one live boolean and cannot overwrite the derived dirty flag',()=>{
  const saved={prompt_snapshot_id:'one',name:'Sample',note:'',tags:['a']};
  const state={preferenceDirty:false,upstreamDraft:'',snapshots:{detail:{data:{snapshot:saved}}},snapshotDraft:{id:'one',name:'Sample',note:'',tags:'a'}};
  const window={};installUnsavedFlag(window,()=>state);assert.equal(window.__CCWA_HAS_UNSAVED_CHANGES__,false);
  state.snapshotDraft.note='edited';assert.equal(window.__CCWA_HAS_UNSAVED_CHANGES__,true);
  state.snapshotDraft.note='';state.upstreamDraft='https://example.invalid';assert.equal(hasUnsavedChanges(state),true);
  state.upstreamDraft='';state.preferenceDirty=true;assert.equal(hasUnsavedChanges(state),true);
  assert.throws(()=>{window.__CCWA_HAS_UNSAVED_CHANGES__=false;},TypeError);
});
