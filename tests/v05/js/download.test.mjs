import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {createSha256} from '../../../src/static/v05/core/sha256.mjs';
import {downloadTo} from '../../../src/static/v05/services/download.mjs';
test('incremental SHA256 matches native digest at padding and chunk boundaries',()=>{
  for(const size of [0,1,55,56,63,64,65,127,128,129,1048577]){const bytes=Uint8Array.from({length:size},(_,index)=>(index*37+11)%256);const expected=createHash('sha256').update(bytes).digest('hex');for(const chunk of [1,17,64,10007]){const hash=createSha256();for(let offset=0;offset<size;offset+=chunk)hash.update(bytes.subarray(offset,offset+chunk));assert.equal(hash.digest(),expected,`${size}/${chunk}`);assert.throws(()=>hash.update(new Uint8Array()));}}
});
test('streaming export validates all bytes before committing and aborts corrupt output',async()=>{
  const bytes=new Uint8Array(1048580).fill(83),sha256=createHash('sha256').update(bytes).digest('hex');const descriptor={download_id:'synthetic',size:bytes.length,sha256};
  const api={async readRaw(name,options){return {bytes:bytes.slice(options.range.start,options.range.end),range:{...options.range,total:bytes.length},etag:'"fixed"'};}};
  let written=0,closed=false,aborted=false;const sink={async write(block){written+=block.length;},async close(){closed=true;},async abort(){aborted=true;}};
  await downloadTo(api,descriptor,sink,{yieldFrame:async()=>{}});assert.equal(written,bytes.length);assert.equal(closed,true);assert.equal(aborted,false);
  closed=false;bytes[1]^=1;await assert.rejects(downloadTo(api,descriptor,sink,{yieldFrame:async()=>{}}),{code:'contract_invalid'});assert.equal(closed,false);assert.equal(aborted,true);
});
