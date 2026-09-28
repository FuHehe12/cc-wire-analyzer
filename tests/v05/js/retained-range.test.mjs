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

test('partial or empty source bounds never silently become the backend recent default',async()=>{
  for(const partial of [false,true]){
    const api={read:async()=>({...envelope({items:[]}),coverage:{complete:!partial}})};
    await assert.rejects(()=>discovery.readRetainedRange({api,contracts,origin:'http://localhost',source:'all',signal:new AbortController().signal,watchJob:assert.fail}));
  }
});
