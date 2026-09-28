import test from 'node:test';
import assert from 'node:assert/strict';
import {createRetentionController,retentionShortens} from '../../../src/static/v05/services/retention.mjs';
import {renderRetention} from '../../../src/static/v05/views/retention.mjs';
import {hasUnsavedChanges} from '../../../src/static/v05/core/drafts.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {envelope,deferred} from './support.mjs';
const settings={revision:4,retention:{retention_days:30,cache_days:7}};
const preview={preview_token:'fixed-token',retention_days:3,settings_revision:4,catalog_revision:9,count:2,bytes:42,first_day:'2026-09-01',last_day:'2026-09-02',expires_at:2000000};
const days={minimum:0,maximum:36500};
const spec={input_schema:{properties:{changes:{properties:{retention:{properties:{retention_days:days,cache_days:days}}}}}}};
const contracts={has:()=>true,get:()=>({spec})};
test('shortening from permanent needs preview and confirmation uses fixed token/revision; cancellation retains draft',async()=>{
  assert.equal(retentionShortens(0,3),true);assert.equal(retentionShortens(30,0),false);const calls=[];const controller=createRetentionController({api:{},contracts,now:()=>1000,onSettings(){},write:async(op,body)=>{calls.push({op,body});return envelope(op==='ui.retention.preview'?preview:{revision:5,retention:body.changes.retention});}});controller.sync(settings);controller.edit('retention_days',3);await controller.prepare();assert.equal(calls.length,1);assert.equal(controller.snapshot().preview.count,2);controller.dismiss();assert.equal(controller.snapshot().dirty,true);assert.equal(controller.snapshot().draft.retention_days,3);await controller.prepare();await controller.confirm();assert.deepEqual(calls.at(-1),{op:'ui.config.save',body:{expected_revision:4,changes:{retention:{retention_days:3,cache_days:7}},retention_preview_token:'fixed-token'}});assert.equal(controller.snapshot().dirty,false);controller.dispose();
});
test('edited draft invalidates in-flight preview and settings conflict requires another preview',async()=>{
  const wait=deferred();let calls=0;const controller=createRetentionController({api:{},contracts,onSettings(){},write:async()=>{calls++;return wait.promise;}});controller.sync(settings);controller.edit('retention_days',3);const pending=controller.prepare();controller.edit('cache_days',0);wait.resolve(envelope(preview));await pending;assert.equal(controller.snapshot().preview,null);assert.equal(controller.snapshot().dirty,true);assert.equal(calls,1);controller.dispose();
  const conflict=createRetentionController({api:{},contracts,now:()=>1000,onSettings(){},write:async op=>{if(op==='ui.retention.preview')return envelope(preview);throw Object.assign(Error('catalog changed'),{code:'revision_conflict'});}});conflict.sync(settings);conflict.edit('retention_days',3);await conflict.prepare();await conflict.confirm();assert.equal(conflict.snapshot().preview,null);assert.equal(conflict.snapshot().error.code,'revision_conflict');assert.equal(conflict.snapshot().dirty,true);
});
test('expired retention preview never writes and extension/permanent settings do not invoke preview',async()=>{
  const calls=[];const controller=createRetentionController({api:{},contracts,now:()=>999999,onSettings(){},write:async(op,body)=>{calls.push(op);return envelope(op==='ui.retention.preview'?preview:{revision:5,retention:body.changes.retention});}});controller.sync(settings);controller.edit('retention_days',3);await controller.prepare();await assert.rejects(controller.confirm(),{code:'preview_expired'});assert.equal(calls.length,1);assert.equal(controller.snapshot().preview,null);assert.equal(controller.snapshot().error.code,'preview_expired');assert.equal(controller.snapshot().dirty,true);controller.edit('retention_days',0);await controller.prepare();assert.deepEqual(calls,['ui.retention.preview','ui.config.save']);assert.equal(hasUnsavedChanges({retention:{dirty:true}}),true);
});
test('retention review shows affected dates, irreversible scope and microsecond expiry in three languages',()=>{
  for(const language of ['zh','en','ja']){const t=key=>ui(key,language),html=renderRetention({authorized:true,contracts,language,retention:{draft:settings.retention,dirty:true,preview}},t);assert.ok(html.includes(t('retention_delete_notice')));assert.ok(html.includes(t('cache_days_help')));assert.ok(html.includes('2026-09-01'));assert.ok(html.includes('42 B'));assert.ok(!html.includes('undefined'));}
});
