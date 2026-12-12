import test from 'node:test';
import assert from 'node:assert/strict';
import {ApiError,errorSnapshot} from '../../../src/static/v05/services/errors.mjs';
import {panelError} from '../../../src/static/v05/views/panel-error.mjs';
import {faultRows,faultText} from '../../../src/static/v05/i18n/faults.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';

test('panel errors read the actual API envelope and translate again after a language switch',()=>{
  const error=new ApiError({request_id:'fixture',error:{code:'integrity_failed',message:'旧语言消息',retryable:false,
    details:{reason:'update_checksum_mismatch'},action:{kind:'none',params:{}}}},400);
  const snapshot=errorSnapshot(error);
  assert.equal(snapshot.reason,'update_checksum_mismatch');
  for(const language of ['zh','en','ja']){
    const html=panelError(snapshot,{language},key=>ui(key,language));
    assert.ok(html.includes(ui('fault_update_checksum_mismatch',language)));
    assert.ok(!html.includes('旧语言消息'));
  }
});

test('unknown panel faults use localized catalog or fallback and escape diagnostic code',()=>{
  const state={language:'en',contracts:{guide:{errors:[{code:'busy',messages:{en:'Try again later'}}]}}};
  assert.ok(panelError({code:'busy'},state,key=>ui(key,'en')).includes('Try again later'));
  const html=panelError({code:'<script>alert(1)</script>',reason:'private path'},state,key=>ui(key,'en'));
  assert.ok(html.includes(ui('fault_unknown','en')));
  assert.ok(!html.includes('<script>')&&!html.includes('private path'));
});

test('R2-L8 observation failure has a localized fault in every language',()=>{
  for(const language of [0,1,2]){
    const text=faultText('client_observation_failed',key=>faultRows[key][language]);
    assert.notEqual(text,faultRows.fault_unknown[language]);
    assert.ok(text.length>8);
  }
});


import {recordingWarning} from '../../../src/static/v05/views/runtime.mjs';
test('cleanup remains a translated notice alongside observation failures',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language);
    const html=recordingWarning({health:{clients:{errors:['client_observation_failed','launch_cleanup_unresolved']}}},t);
    assert.ok(html.includes(t('fault_launch_cleanup_unresolved'))&&html.includes(t('fault_client_observation_failed')));
    assert.ok(!html.includes('launch_cleanup_unresolved'));
    assert.ok(!recordingWarning({health:{clients:{last_error:'launch_cleanup_unresolved'}}},t).includes('role="alert"'));
  }
});
