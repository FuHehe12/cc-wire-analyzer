import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {createUploadIntent,createUploadSession} from '../../../src/static/v05/services/upload.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {createApiClient,createWriteIntent} from '../../../src/static/v05/services/http.mjs';
import {guide,operation,object,response,envelope,token,uuid} from './support.mjs';
const registry=()=>createContracts(guide([operation('ui.upload','POST','/api/ui/uploads',{request_media_type:'application/octet-stream',input_headers:{content_range:'Content-Range',chunk_sha256:'X-Chunk-SHA256',upload_id:'X-Upload-ID',filename:'X-Filename'},input_schema:object({content_range:{type:'string'},chunk_sha256:{type:'string'},upload_id:{type:'string'},filename:{type:'string','x-header-encoding':'percent-encoded-utf8'}},['content_range','chunk_sha256']),output_schema:{type:'object'}})]));
test('binary upload uses registered headers, exact bytes, Unicode filename and immutable retry identity',async()=>{
  const contracts=registry(),seen=[];const bytes=new TextEncoder().encode('甲😀');const original=bytes.slice();
  const intent=await createUploadIntent(contracts,{bytes,start:0,total:bytes.length,filename:'中文.ccwa'},{uuid});bytes.fill(0);
  assert.throws(()=>createWriteIntent(contracts,'ui.upload',{body:intent.body}));
  const api=createApiClient({origin:'http://localhost:5150',contracts,fetchImpl:async(url,options)=>{seen.push(options);return response(envelope({}));}});api.setUiToken(token);
  await api.upload(intent);await api.upload(intent);
  assert.deepEqual(seen[0].body,original);assert.equal(seen[0].headers['Content-Type'],'application/octet-stream');assert.equal(decodeURIComponent(seen[0].headers['X-Filename']),'中文.ccwa');assert.equal(seen[0].headers['X-Chunk-SHA256'],createHash('sha256').update(original).digest('hex'));assert.equal(seen[0].headers['Idempotency-Key'],seen[1].headers['Idempotency-Key']);api.dispose();
});
test('upload resumes an uncertain range using the same key and never skips unacknowledged bytes',async()=>{
  const contracts=registry(),seen=[];let calls=0,index=0;const file=new File(['abcdef'],'synthetic.ccwa');
  const upload=createUploadSession({contracts,file,chunkBytes:3,uuid:()=>`11111111-1111-4111-8111-${String(++index).padStart(12,'0')}`,api:{async upload(intent){seen.push(intent);if(++calls===1)throw Object.assign(new Error(),{code:'outcome_unknown'});return envelope({upload_id:'11111111-1111-4111-8111-000000000001',size:6,received_bytes:calls===2?3:6,state:calls===2?'partial':'ready'});}}});
  await assert.rejects(upload.resume());assert.equal(upload.snapshot().received,0);assert.equal(upload.snapshot().state,'outcome_unknown');await upload.resume();assert.equal(seen[0],seen[1]);assert.equal(seen[2].body.upload_id,seen[0].idempotencyKey);assert.equal(upload.snapshot().state,'complete');upload.dispose();
});
test('unregistered header override and unknown encoding are rejected before transport',()=>{
  const source=guide([operation('ui.upload','POST','/api/ui/uploads',{request_media_type:'application/octet-stream',input_headers:{expected_runtime_revision:'Authorization'}})]);assert.throws(()=>createContracts(source));
  source.operations[0].input_headers={expected_runtime_revision:'X-Upload-ID'};source.operations[0].input_schema.properties.expected_runtime_revision['x-header-encoding']='execute';assert.throws(()=>createContracts(source));
});
