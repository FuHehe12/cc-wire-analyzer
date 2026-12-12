import test from 'node:test';
import assert from 'node:assert/strict';
import {recordingLabel,renderRuntime} from '../../../src/static/v05/views/runtime.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';

test('unknown peer recording state is distinct from stopped and offline',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language);
    for(const state of ['unknown','future_state',null]){
      assert.equal(recordingLabel({recording_state:state},t),t('recording_unknown'));
      assert.notEqual(t('recording_unknown'),t('stopped'));
    }
    assert.equal(recordingLabel({recording_state:'stopped'},t),t('stopped'));
    assert.equal(recordingLabel(null,t),t('offline'));
  }
});

test('the recording column names the state without asserting that all peers record',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language);
    const html=renderRuntime({system:{data:{instances:[{status:'online',recording_state:'unknown'}]}}},t);
    assert.ok(html.includes('<th>'+t('system_recording_state')+'</th>'));
    assert.ok(!html.includes('<th>'+t('recording')+'</th>'));
    assert.ok(html.includes('<td>'+t('recording_unknown')+'</td>'));
  }
});
