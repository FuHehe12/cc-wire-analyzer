import test from 'node:test';
import assert from 'node:assert/strict';
import {requestRow} from '../../../src/static/v05/views/models.mjs';
import {translate} from '../../../src/static/v05/i18n/messages.mjs';
import {semanticLabel} from '../../../src/static/v05/i18n/evidence.mjs';

test('cancelled and interrupted responses retain distinct labels in all languages',()=>{
  for(const language of ['zh','en','ja']) for(const status of ['cancelled','interrupted']){
    const row=requestRow({source_id:'11111111-1111-4111-8111-111111111111',step_id:'st_fixture',
      status,ingest_seq:1,started_at:'now',client:null,model:null,capture_state:'complete',parse_state:'partial',
      membership:'unknown',session_id:null,turn_id:null,actor_id:null,preview:null,
      usage:{},changes:{parameters:{state:'unknown',changed_names:[],compared_step_id:null}},annotation:{star:false,revision:0}},language);
    assert.equal(row.status.label,translate(status,language));
    assert.notEqual(row.status.label,translate('network_error',language));
    assert.equal(semanticLabel(status,key=>translate(key,language)),row.status.label);
  }
});
