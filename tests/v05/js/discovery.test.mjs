import test from 'node:test';
import assert from 'node:assert/strict';
import {createDiscoveryController,discoveryFacets,recordedDayRange,termLabel} from '../../../src/static/v05/services/discovery.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {renderScope,renderNewRecords} from '../../../src/static/v05/views/discovery.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {guide,operation,object,envelope,deferred} from './support.mjs';
const operations=[['sources.list','/api/sources'],['sources.dates','/api/sources/{id}/dates'],['ui.filters.get','/api/ui/filters'],['ui.steps.changes','/api/ui/steps/changes'],['vocabulary.get','/api/vocabulary']];
const registry=createContracts(guide(operations.map(([id,path])=>operation(id,'GET',path,{params_schema:object({cursor:{type:'string'},source:{type:'string'},snapshot_id:{type:'string'},version:{type:'string'},limit:{type:'integer'},max_bytes:{type:'integer'}},[]),output_schema:{type:'object'}}))));
const counts=(count,next=null,snapshot='counted')=>({...envelope({new_count:count,pending_count:0,complete:!next,baseline_ingest_seq:1,latest_ingest_seq:9}),snapshot_id:snapshot,next:{page:next,parts:[]}});
test('an unapplied source has a visible submit button outside the filter popover',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language),scope={source:'local',since:'2026-09-09T08:00:00Z',until:'2026-09-12T08:00:00Z'};
    for(const source of ['local','all','imported']){
      const filters={source,since:'',until:'',client:[],model:[],star:''};
      const state={language,scope,filters,contracts:registry,rangePreset:{name:'all',...scope}};
      const html=renderScope(state,t);
      const beside=html.split('</select>')[1].split('<div class="range-presets"')[0];
      assert.equal(beside.includes('type="submit"'),source!==scope.source);
      if(source!==scope.source)assert.ok(beside.includes(t('apply')));
      const custom=renderScope({...state,customRange:true},t).split('<details')[0];
      assert.equal(custom.match(/type="submit"/g)?.length,1);
      assert.equal(scope.source,'local');
    }
  }
});
test('new count continuations replace cumulative values and every new cycle uses the original list baseline',async()=>{
  const seen=[];let cycle=0;const controller=createDiscoveryController({api:{async read(op,options){seen.push(options.params);return options.params.cursor?counts(5):counts(++cycle,'/api/ui/steps/changes?cursor=next');}},contracts:registry,origin:'http://localhost',authorized:true,watchJob(){}});controller.baseline('list-baseline');await controller.count();assert.equal(controller.snapshot().counts.new_count,1);await controller.count();assert.equal(controller.snapshot().counts.new_count,5);await controller.count();assert.deepEqual(seen,[{snapshot_id:'list-baseline',limit:100,max_bytes:65536},{cursor:'next'},{snapshot_id:'list-baseline',limit:100,max_bytes:65536}]);controller.dispose();
});
test('late counts cannot update a new baseline and readonly browsers never call UI-only discovery',async()=>{
  const late=deferred();let calls=0;const controller=createDiscoveryController({api:{read:()=>{calls++;return late.promise;}},contracts:registry,origin:'http://localhost',authorized:true,watchJob(){}});controller.baseline('old');const pending=controller.count();controller.baseline('new');late.resolve(counts(99));await pending;assert.equal(controller.snapshot().counts,null);controller.dispose();
  const readonly=createDiscoveryController({api:{read:()=>{calls++;throw Error();}},contracts:registry,origin:'http://localhost',authorized:false,watchJob(){}});readonly.baseline('id');await readonly.count();await readonly.facets({source:'local'});assert.equal(calls,1);readonly.dispose();
});
test('facet pages merge by dimension/value without recomputing self-exclusion counts and source date uses observed bounds',()=>{
  const first=envelope({scope:{model:['A']},facets:[{field:'model',complete:false,missing_count:2,not_computed_count:1,items:[{value:'A',count:4,selected:true}]}]}),second=envelope({scope:{model:['A']},facets:[{field:'model',complete:true,missing_count:2,not_computed_count:1,items:[{value:'B',count:6,selected:false}]}]});
  const facet=discoveryFacets({facets:{pages:[first,second]}})[0];assert.deepEqual(facet.items.map(item=>item.count),[4,6]);assert.equal(facet.missing_count,2);
  assert.equal(recordedDayRange({day:'2026-09-28'}),null);const range=recordedDayRange({source_id:'source',first_seen:'2026-09-27T16:12:30.000001Z',last_seen:'2026-09-28T03:40:00.000999Z'});assert.deepEqual(range,{source:'source',since:'2026-09-27T16:12:30.000Z',until:'2026-09-28T03:40:00.001Z'});
});
test('terminology cache validates unchanged version and the filter view does not interpret candidate markup',async()=>{
  let count=0;const body={version:'v1',unchanged:false,terms:[{key:'request_kind.main',labels:{zh:'主请求',en:'Main request',ja:'メイン'},definition_key:null}]};const controller=createDiscoveryController({api:{read:async()=>envelope(++count===1?body:{version:'v1',unchanged:true,terms:[]})},contracts:registry,origin:'http://localhost',watchJob(){}});await controller.vocabulary();await controller.vocabulary();assert.equal(termLabel(controller.snapshot().vocabulary,'request_kind','main','zh'),'主请求');assert.equal(termLabel(controller.snapshot().vocabulary,'request_kind','future','en'),'future');controller.dispose();
  const hostile='<img onerror=x>';for(const language of ['zh','en','ja']){const t=key=>ui(key,language),state={language,authorized:true,contracts:registry,filters:{source:'all',since:'',until:'',client:[],model:[hostile],star:''},discovery:{sources:{pages:[envelope({items:[{source_id:'source',display_name:hostile,step_count:2}]})]},facets:{pages:[envelope({facets:[{field:'model',items:[{value:hostile,label_key:null,count:2}],complete:false,missing_count:0,not_computed_count:1}]})]},counts:{new_count:5,pending_count:1,complete:false,status:'ready'}}};const html=renderScope(state,t)+renderNewRecords(state,t);assert.ok(!html.includes('<img'));assert.ok(html.includes('&lt;img'));assert.ok(html.includes(t('facet_counts_note')));assert.ok(html.includes(t('new_records_minimum')));assert.ok(!html.includes('undefined'));}
});

test('unchanged catalog does not repeatedly freeze a new count query and consume snapshot leases',async()=>{
  let calls=0;const controller=createDiscoveryController({api:{read:async()=>{calls++;return counts(0);}},contracts:registry,origin:'http://localhost',authorized:true,watchJob(){}});controller.baseline('baseline');await controller.count({catalogRevision:9});await controller.count({catalogRevision:9});assert.equal(calls,1);await controller.count({catalogRevision:10});assert.equal(calls,2);controller.dispose();
});
