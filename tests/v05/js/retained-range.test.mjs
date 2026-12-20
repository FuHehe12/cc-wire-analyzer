import test from 'node:test';
import assert from 'node:assert/strict';
import * as discovery from '../../../src/static/v05/services/discovery.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {guide,operation,object,envelope} from './support.mjs';
const contracts=createContracts(guide([operation('sources.list','GET','/api/sources',{params_schema:object({source:{type:'string'},cursor:{type:'string'},limit:{type:'integer'},max_bytes:{type:'integer'}},[])})]));

test('all retained range includes final source page and preserves the chosen source selector',async()=>{
  const rows=[{local:true,source_id:'a',first_seen:'2020-01-01T00:00:00Z',last_seen:'2021-01-01T00:00:00Z'},
    {local:false,source_id:'b',first_seen:'2010-01-01T00:00:00Z',last_seen:'2026-01-01T00:00:00Z'}];
  const calls=[];const api={read:async(op,{params})=>{calls.push(params);const page=envelope({items:[rows[params.cursor?1:0]]});if(!params.cursor)page.next.page='/api/sources?cursor=second';return page;}};
  const options={api,contracts,origin:'http://localhost',signal:new AbortController().signal,watchJob:assert.fail};
  assert.deepEqual(await discovery.readRetainedRange({...options,source:'all'}),{source:'all',since:'2010-01-01T00:00:00.000Z',until:'2026-01-01T00:00:00.001Z'});
  assert.equal(calls.length,2);
  assert.deepEqual(await discovery.readRetainedRange({...options,source:'local'}),{source:'local',since:'2020-01-01T00:00:00.000Z',until:'2021-01-01T00:00:00.001Z'});
});

const sourceRow={source_id:'a',local:true,step_count:1,first_seen:'2026-01-02T03:04:05.123456Z',last_seen:'2026-01-02T03:04:06.789123Z'};
const retained=read=>discovery.readRetainedRange({api:{read},contracts,origin:'http://localhost',source:'all',signal:new AbortController().signal,watchJob:assert.fail});

test('partial evidence still contributes its observed timestamps to the retained range',async()=>{
  const empty={source_id:'b',local:false,step_count:0,first_seen:null,last_seen:null};
  const page=envelope({items:[empty,sourceRow]});
  Object.assign(page.coverage,{complete:false,parsed:0,partial:1,reasons:['partial_evidence']});
  assert.deepEqual(await retained(async()=>page),{source:'all',since:'2026-01-02T03:04:05.123Z',until:'2026-01-02T03:04:06.790Z'});
  assert.equal(page.coverage.complete,false);
});

test('invalid bounds or an unfinished or changed directory cannot narrow the retained range',async()=>{
  for(const bad of [{first_seen:null,last_seen:null},{last_seen:'invalid'},{last_seen:'2026-01-01T00:00:00Z'}]){
    await assert.rejects(retained(async()=>envelope({items:[sourceRow,{...sourceRow,...bad,source_id:'b'}]})),{code:'contract_invalid'});
  }
  const page=envelope({items:[sourceRow]});
  await assert.rejects(retained(async()=>({...page,snapshot_id:null})),{code:'contract_invalid'});
  await assert.rejects(retained(async()=>({...page,truncated:true})),{code:'contract_invalid'});
  const more={...page,truncated:true,next:{page:'/api/sources?cursor=next',parts:[]}};
  await assert.rejects(retained(async()=>more),{code:'contract_invalid'});
  await assert.rejects(retained(async(_, {params})=>params.cursor?{...page,snapshot_id:'qs_other'}:more),{code:'contract_invalid'});
});

test('partial or empty source bounds never silently become the backend recent default',async()=>{
  for(const partial of [false,true]){
    const api={read:async()=>({...envelope({items:[]}),coverage:{complete:!partial}})};
    await assert.rejects(()=>discovery.readRetainedRange({api,contracts,origin:'http://localhost',source:'all',signal:new AbortController().signal,watchJob:assert.fail}));
  }
});
