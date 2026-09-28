import test from 'node:test';
import assert from 'node:assert/strict';
import {openPanorama} from '../../../src/static/v05/services/panorama.mjs';
import {createDetailsController} from '../../../src/static/v05/services/details.mjs';
import {createCache} from '../../../src/static/v05/services/cache.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {ApiError} from '../../../src/static/v05/services/errors.mjs';
import {guide,operation,object,envelope} from './support.mjs';

test('failed cross-request navigation clears both panes and an explicit refresh obtains a new snapshot',async()=>{
  const source='11111111-1111-4111-8111-111111111111',old={source_id:source,type:'step',id:'st_old'},next={...old,id:'st_new'};
  const contracts=createContracts(guide(['get','request','response'].map(name=>operation(`steps.${name}`,'GET',`/api/steps/{id}${name==='get'?'':`/${name}`}`,{params_schema:object({},[]),output_schema:{type:'object'}}))));
  let expired=false;const calls=[],cache=createCache();
  const api={async read(name,{path,params}){
    calls.push({name,path,params});
    if(expired&&params.snapshot_id==='expired')throw new ApiError({error:{code:'cursor_expired',message:'Expired',retryable:false,details:{},action:{kind:'restart_query',params:{}}},request_id:'synthetic-error'},409);
    const page=envelope(name==='steps.get'?{step:{step_id:path.id,source_id:source},pending:false,parts:[]}:{step_id:path.id,direction:name.split('.')[1],parts:[]});
    page.snapshot_id=params.snapshot_id||'fresh-snapshot';return page;
  }};
  const controllers=Object.fromEntries(['preview','request','response'].map(pane=>[pane,createDetailsController({api,contracts,cache,origin:'http://localhost:5150'})]));
  try{
    await openPanorama({controllers,cache,ref:old});
    assert.equal(controllers.request.snapshot().ref.id,old.id);
    expired=true;
    await assert.rejects(openPanorama({controllers,cache,ref:next,snapshotId:'expired'}),error=>error instanceof ApiError&&error.code==='cursor_expired');
    assert.equal(controllers.request.snapshot().ref,null);
    assert.equal(controllers.response.snapshot().ref,null);
    assert.equal(controllers.preview.snapshot().ref.id,next.id);
    await openPanorama({controllers,cache,ref:next,fresh:true});
    for(const pane of ['request','response'])assert.equal(controllers[pane].snapshot().ref.id,next.id);
    assert.equal(calls.findLast(call=>call.name==='steps.get').params.snapshot_id,'fresh-snapshot');
  }finally{Object.values(controllers).forEach(controller=>controller.dispose());cache.clear();}
});
