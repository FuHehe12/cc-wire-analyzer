import test from 'node:test';
import assert from 'node:assert/strict';
import {createManagementController} from '../../../src/static/v05/services/management.mjs';
import {renderStorage,renderTransfers} from '../../../src/static/v05/views/management.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';

test('selected storage rebuild submits once and refreshes only after job completion',async()=>{
  const calls=[],finished=[];let done;
  const controller=createManagementController({api:{},contracts:new Set(['ui.storage.rebuild']),
    write:async(operation,body)=>{calls.push({operation,body});return {data:{job_id:'rebuild'}};},
    watchJob:(job,callback)=>{done=callback;},onFinished:(...args)=>finished.push(args)});
  const selection={source_id:'source',dates:['2026-09-28']};
  await controller.rebuild(selection);await controller.rebuild(selection);
  assert.deepEqual(calls,[{operation:'ui.storage.rebuild',body:selection}]);
  assert.equal(controller.snapshot().rebuildState,'running');assert.equal(finished.length,0);
  await done({state:'succeeded'});
  assert.equal(controller.snapshot().rebuildState,'complete');assert.equal(finished[0][1],'rebuild');
});
test('rebuild UI respects selection, capability and active job in all languages',()=>{
  const base={authorized:true,contracts:new Set(['ui.storage.rebuild']),storageSource:'source',storageDates:['2026-09-28'],
    storage:{data:{sources:[],days:[{source_id:'source',day:'2026-09-28',available:true}]},next:{}},management:{rebuildState:'running'}};
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language),html=renderStorage({...base,language},t);
    assert.match(html,/data-action="storage-rebuild"[^>]*disabled/);
    assert.ok(renderTransfers({...base,language},t).includes(t('rebuild_running')));
    assert.notEqual(t('rebuild_selected'),'rebuild_selected');
  }
  assert.ok(!renderStorage({...base,contracts:new Set()},key=>key).includes('storage-rebuild'));
});
