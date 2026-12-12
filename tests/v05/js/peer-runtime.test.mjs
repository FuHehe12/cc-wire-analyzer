import test from 'node:test';
import assert from 'node:assert/strict';
import {recordingLabel} from '../../../src/static/v05/views/runtime.mjs';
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
