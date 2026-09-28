import test from 'node:test';
import assert from 'node:assert/strict';
import {currentDisplay,requestColumns,editDisplay,preferenceChanges,restoreWorkspace} from '../../../src/static/v05/core/display.mjs';
import {completeAnalysisText} from '../../../src/static/v05/services/analysis-copy.mjs';
import {stopService} from '../../../src/static/v05/services/service-stop.mjs';
import {renderDisplaySettings} from '../../../src/static/v05/views/display.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
const display=()=>({density:'standard',text_size:16,columns:{requests:{order:['annotation','started_at','preview'],visible:['started_at','preview'],widths:{}}},layout:{list_fraction:.42,part_tree_width:208}});
test('display edits use saved column identities, enforce visible and width bounds, and never mutate settings',()=>{
  const state={settings:{display:display()}};
  assert.equal(editDisplay(state,'visible',false,'preview'),true);assert.equal(editDisplay(state,'visible',false,'started_at'),false);assert.equal(editDisplay(state,'width',47,'preview'),false);assert.equal(editDisplay(state,'width',260,'preview'),true);assert.equal(editDisplay(state,'width',99,'not_registered'),false);assert.equal(editDisplay(state,'move',-1,'preview'),true);
  assert.deepEqual(requestColumns(state),['started_at','upstream','changes']);assert.deepEqual(state.settings.display.columns.requests.widths,{});assert.equal(currentDisplay(state).columns.requests.widths.preview,260);assert.equal(state.preferenceDirty,true);
  for(const language of ['zh','en','ja']){const html=renderDisplaySettings(state,key=>ui(key,language));assert.ok(html.includes('value="260"'));assert.ok(!html.includes('undefined'));}
});
test('preferences persist only layout and applied absolute scope, never search text or credentials',()=>{
  const state={settings:{display:display(),workspace:{last_source:'local',last_view:'requests',ranges_by_source:{}}},scope:{source:'synthetic',since:'2026-09-28T00:00:00Z',until:'2026-09-29T00:00:00Z',q:'private query'},view:'sessions',appearance:'dark',language:'en',scale:125,density:'compact',bodySize:20,filters:{},secret:'must not appear'};
  const patch=preferenceChanges(state,'UTC');assert.ok(!JSON.stringify(patch).includes('private query'));assert.ok(!JSON.stringify(patch).includes('must not appear'));assert.equal(patch.workspace.last_view,'sessions');state.settings.workspace=patch.workspace;restoreWorkspace(state,date=>date.toISOString());assert.equal(state.filters.source,'synthetic');assert.equal(state.filters.since,'2026-09-28T00:00:00.000Z');
});
test('tool and compare full copy must start at zero, reach total, and retain the same selected part',async()=>{
  const first={data:{occurrence_id:'r',content:{offset_chars:0,total_chars:3,text:'甲😀'}}},last={data:{occurrence_id:'r',content:{offset_chars:2,total_chars:3,text:'乙'}}};
  let state={snapshotId:'fixed',status:'ready',pages:[first],next:'next'};const controller={snapshot:()=>state,more:async()=>{state={...state,pages:[first,last],next:null};}};
  assert.equal(await completeAnalysisText(controller),'甲😀乙');
  state={...state,pages:[{data:{text:'乙',offset_chars:2,total_chars:3}}]};await assert.rejects(completeAnalysisText(controller));
  state={snapshotId:'fixed',status:'ready',pages:[first],next:'next'};controller.more=async()=>{state={...state,pages:[{data:{...first.data,occurrence_id:'changed'}},last],next:null};};await assert.rejects(completeAnalysisText(controller));
});
test('service exit freezes the reviewed runtime revision and does not retry a rejection',async()=>{
  let runtime={runtime_revision:9},calls=0,seen;
  await assert.rejects(stopService({readRuntime:async()=>runtime,review:async()=>{runtime={runtime_revision:10};return true;},write:async(op,body)=>{calls++;seen={op,body};throw Object.assign(new Error('still active'),{code:'conflict'});}}),{code:'conflict'});
  assert.equal(calls,1);assert.deepEqual(seen,{op:'ui.service.stop',body:{expected_runtime_revision:9}});
});
