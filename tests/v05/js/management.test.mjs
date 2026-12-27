import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {createManagementController,reviewPreview} from '../../../src/static/v05/services/management.mjs';
import {chooseFileSink,BROWSER_SAVE_LIMIT} from '../../../src/static/v05/services/save-file.mjs';
import {rawTo} from '../../../src/static/v05/services/download.mjs';
import {renderTransfers,renderUsage,renderStorage,storageSelection} from '../../../src/static/v05/views/management.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {deferred} from './support.mjs';
const token='11111111-1111-4111-8111-111111111111';
const preview=()=>({preview_token:token,object_ids:['original'],count:1,bytes:42,expires_at:1000000,can_commit:true,validation:{state:'verified'},conflicts:[]});

test('a failed deletion retires its token and shows whether a restart will finish the original selection',async()=>{
  for(const reason of ['delete_not_started','delete_pending_recovery','delete_preview_changed']){
    let fail;
    const manager=createManagementController({api:{},contracts:{},now:()=>0,
      write:async op=>({data:op.endsWith('.preview')?preview():{job_id:'sample'}}),
      watchJob:(_,done,error)=>{fail=error;}});
    await manager.previewDelete('storage',{});
    await manager.confirmPreview(token);
    fail({state:'failed',error:{code:reason==='delete_preview_changed'?'revision_conflict':'file_in_use',details:{reason}}});
    const management=manager.snapshot();
    assert.equal(management.preview,null);
    await assert.rejects(manager.confirmPreview(token),{code:'preview_expired'});
    for(const language of ['zh','en','ja']){
      const t=key=>ui(key,language);
      assert.ok(renderTransfers({language,management},t).includes(t('fault_'+reason)));
    }
    manager.dispose();
  }
});

test('only a completed recording import refreshes the source selector',async()=>{
  for(const [domain,succeeded] of [['storage',true],['storage',false],['snapshots',true]]){
    let complete,fail,refreshes=0;
    const manager=createManagementController({
      api:{},contracts:{},now:()=>0,write:async()=>({data:{job_id:'import'}}),
      watchJob:(_,done,error)=>{complete=done;fail=error;},refreshSources:async()=>{refreshes++;},
    });
    const kind=domain==='storage'?'storage_import_preview':'snapshot_import_preview';
    manager.openPreview({state:'succeeded',result_ref:{kind,preview:{...preview(),days:['2026-09-28']}}});
    await manager.confirmPreview(token);
    assert.equal(refreshes,0);
    if(succeeded)await complete({state:'succeeded'});else fail({state:'failed'});
    assert.equal(refreshes,domain==='storage'&&succeeded?1:0);
    manager.dispose();
  }
});

test('settling an import retires its upload, while failed uploads stay resumable',async()=>{
  for(const outcome of ['conflict','confirmed','retry']){
    let finished,fail=outcome==='retry',writes=0;
    const manager=createManagementController({now:()=>0,
      contracts:{has:()=>true,get:()=>({spec:{request_media_type:'application/octet-stream'},input:value=>value})},
      api:{async upload(intent){
        if(fail)throw new Error('fixture');
        return {data:{upload_id:intent.idempotencyKey,size:1,received_bytes:1,state:'ready'}};
      }},
      write:async()=>({data:{job_id:'job-'+(++writes)}}),watchJob:(_,done)=>{finished=done;},
    });
    const file=new File(['x'],'other.ccwa');
    const job={state:'succeeded',job_id:'job-1',result_ref:{kind:'storage_import_preview',
      preview:{...preview(),days:['2026-12-20'],can_commit:outcome!=='conflict'}}};
    if(fail){
      await assert.rejects(manager.importFile('storage',file),/fixture/);
      manager.openPreview(job);manager.dismissPreview();
      assert.equal(manager.snapshot().upload.state,'error');
      fail=false;await manager.resumeUpload();
    }else await manager.importFile('storage',file);
    await finished(job);
    assert.equal(manager.snapshot().upload.state,'complete');
    if(outcome==='confirmed'){
      await manager.confirmPreview(token);
      manager.dismissPreview();
      assert.equal(manager.snapshot().phase,'committing');
      await finished({state:'succeeded'});
    }else manager.dismissPreview();
    assert.equal(manager.snapshot().upload,null);
    assert.equal(manager.snapshot().preview,null);
    assert.equal(writes,outcome==='confirmed'?2:1);
    manager.openPreview(job);
    assert.equal(manager.snapshot().preview.preview_token,token);
    assert.equal(manager.snapshot().upload,null);
    manager.dispose();
  }
});

test('delete preview shows frozen source name and origin, safely in every language',()=>{
  const data={...preview(),kind:'delete',domain:'storage',object_ids:[{source_id:token,day:'2026-09-28',source_name:'Lab <img>',storage_class:'imported'}]};
  for(const language of ['zh','en','ja']){
    const html=renderTransfers({language,management:{preview:data}},key=>ui(key,language));
    assert.ok(html.includes('Lab &lt;img&gt;'));
    assert.ok(!html.includes('source_id'));
    assert.ok(html.includes('2026-09-28'));
  }
});
test('only recording deletion reports affected marks and never turns an unknown count into zero',()=>{
  const data={...preview(),kind:'delete',domain:'storage',annotation_impact:{stars:0,step_notes:2,thread_notes:null}};
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language);
    const view=extra=>renderTransfers({language,management:{preview:{...data,...extra}}},t);
    assert.ok(view({}).includes(t('affected_stars')+' 0'));
    assert.ok(view({}).includes(t('affected_step_notes')+' 2'));
    assert.ok(view({}).includes(t('affected_thread_notes')+' '+t('affected_unknown')));
    assert.ok(!view({domain:'snapshots'}).includes(t('affected_stars')));
    assert.ok(!view({kind:'import'}).includes(t('affected_stars')));
  }
});
test('transfer details scroll separately from preview actions for both import and delete',()=>{
  const css=readFileSync(new URL('../../../src/static/v05/styles/workspace.css',import.meta.url),'utf8');
  for(const kind of ['import','delete'])for(const can_commit of [true,false]){
    const data={...preview(),kind,can_commit,expires_at:(Date.now()+60000)*1000,
      conflicts:can_commit?[]:[{field:'collision'}]};
    const transfer={filename:'sample.ccwa',received:200,total:200};
    const management={preview:data,exportFile:{filename:'sample.ccwa',size:200},
      upload:{...transfer,state:'complete'},download:{...transfer,state:'saved'}};
    const html=renderTransfers({language:'zh',management},key=>ui(key,'zh'));
    assert.ok(html.includes('data-scroll="transfer-details"'));
    const actions=html.split('</div><div class="transfer-actions">')[1];
    assert.ok(actions&&actions.includes('management-dismiss'));
    assert.equal(actions.match(/data-action="management-confirm"[^>]+/)[0].includes('disabled'),!can_commit);
    const expected=kind==='delete'?'delete_warning':can_commit?'import_verified':'conflicts';
    assert.ok(actions.includes(ui(expected,'zh')));
    if(!can_commit){
      assert.ok(actions.includes(ui('conflicts','zh')+' 1'));
      assert.ok(!actions.includes(ui('import_verified','zh')));
    }
  }
  assert.match(css,/\.transfer-details\s*\{[^}]*overflow:\s*auto/);
  assert.match(css,/\.transfer-actions\s*\{[^}]*flex:\s*none/);
});
test('pending picker cancellation is immediate, retry is independent, late destination is never opened for writing',async()=>{
  const choices=[deferred(),deferred()];let picked=0,created=0,reads=0;
  const host={showSaveFilePicker:()=>choices[picked++].promise};
  const manager=createManagementController({api:{readRaw:()=>{reads++;}},contracts:{},write:()=>{},watchJob:()=>{},host,now:()=>0});
  const descriptor={filename:'Synthetic.ccwasnap',size:1,expires_at:100};
  const first=manager.download(descriptor);assert.equal(manager.snapshot().download.state,'choosing');manager.cancelDownload();assert.equal(manager.snapshot().download.state,'cancelled');
  const second=manager.download(descriptor);assert.equal(picked,2);assert.equal(manager.snapshot().download.state,'choosing');
  choices[0].resolve({createWritable:()=>{created++;}});await first;assert.equal(created,0);assert.equal(reads,0);assert.equal(manager.snapshot().download.state,'choosing');
  manager.cancelDownload();choices[1].reject(new DOMException('Cancelled','AbortError'));await second;assert.equal(manager.snapshot().download.state,'cancelled');manager.dispose();
});
test('export reports preparation and preserves a verified descriptor for a separate user save click',async()=>{
  let finished;const manager=createManagementController({api:{},contracts:{},write:async()=>({data:{job_id:'job'}}),watchJob:(job,done)=>{finished=done;}});
  await manager.export('snapshots',{ids:['synthetic']});assert.equal(manager.snapshot().exportState,'preparing');
  const descriptor={kind:'download',download_id:'bundle',filename:'中文.ccwasnap',size:42,sha256:'a'.repeat(64),expires_at:999999999};finished({result_ref:descriptor});
  assert.equal(manager.snapshot().exportState,'ready');assert.deepEqual(manager.snapshot().exportFile,descriptor);assert.equal(manager.snapshot().download,null);
  for(const language of ['zh','en','ja']){const t=key=>ui(key,language),html=renderTransfers({management:manager.snapshot()},t);assert.ok(html.includes(t('export_ready')));assert.ok(html.includes('data-action="export-save"'));assert.ok(!html.includes(t('download_saved')));}
  manager.dispose();
});
test('only a committed save of the current export replaces its unsaved notice',async()=>{
  const bytes=Uint8Array.of(1,2,3);
  const descriptor={kind:'download',download_id:'current',filename:'recordings.ccwa',
    size:bytes.length,sha256:createHash('sha256').update(bytes).digest('hex'),expires_at:100};
  let outcome='cancel',finish;
  const host={async showSaveFilePicker(){
    if(outcome==='cancel')throw new DOMException('Cancel','AbortError');
    return {async createWritable(){return {async write(){},async abort(){},async close(){if(outcome==='error')throw Error('Disk full');}};}};
  }};
  const manager=createManagementController({host,now:()=>0,contracts:{},api:{async readRaw(){return {bytes,range:{total:bytes.length}};}},
    write:async()=>({data:{job_id:'job'}}),watchJob:(job,done)=>{finish=done;}});
  const prepare=async file=>{await manager.export('storage',{});finish({result_ref:file});};
  function check(saved){
    for(const language of ['zh','en','ja']){
      const t=key=>ui(key,language),html=renderTransfers({management:manager.snapshot()},t);
      assert.equal(html.includes(t('export_ready')),!saved);
      assert.ok(html.includes('data-action="export-save"'));
      assert.ok(html.includes(t(saved?'save_export_copy':'save_export')));
      if(saved)assert.equal(html.split(t('download_saved')).length,2);
    }
  }
  await prepare(descriptor);
  await manager.download(descriptor);check(false);
  outcome='error';await assert.rejects(manager.download(descriptor),/Disk full/);check(false);
  outcome='saved';await manager.download({...descriptor,download_id:'same-name'});check(false);
  await manager.download(descriptor);check(true);
  outcome='cancel';await manager.download(descriptor);check(true);
  await prepare({...descriptor,download_id:'next'});check(false);
  assert.equal(manager.snapshot().exportFile.download_id,'next');
  assert.equal(manager.snapshot().download,null);
  manager.dispose();
});
test('review freezes delete targets; confirmation checks original token, expiry and conflicts',async()=>{
  let clock=0;const writes=[],watched=[];
  const value=preview();const manager=createManagementController({contracts:{},api:{},now:()=>clock,write:async(op,body)=>{writes.push({op,body});return {data:op.endsWith('preview')?value:{job_id:'job'}};},watchJob:(job,done)=>watched.push(done)});
  await manager.previewDelete('snapshots',{ids:['original']});value.object_ids.push('later');assert.deepEqual(manager.snapshot().preview.object_ids,['original']);
  await assert.rejects(manager.confirmPreview('other'));clock=1000001;await assert.rejects(manager.confirmPreview(token),{code:'preview_expired'});
  clock=0;await manager.confirmPreview(token);await manager.confirmPreview(token);assert.equal(writes.length,2);assert.deepEqual(writes[1],{op:'ui.snapshots.delete',body:{preview_token:token}});
  watched[0]({result_ref:{deleted:1}});assert.equal(manager.snapshot().phase,'complete');manager.dispose();
  assert.throws(()=>reviewPreview('storage','import',{...preview(),validation:{state:'failed'},days:[]}));
  const optional=preview();delete optional.bytes;assert.equal(reviewPreview('snapshots','delete',optional).bytes,null);
});
test('native save bridge sends bounded bytes with monotonic offsets and commits only verified hash',async()=>{
  const seen=[];const host={btoa:text=>Buffer.from(text,'binary').toString('base64'),pywebview:{api:{save_begin:async args=>{seen.push(args);return {sink_id:'opaque'};},save_write:async args=>{seen.push(args);return {offset:args.offset+Buffer.from(args.bytes_base64,'base64').length};},save_commit:async args=>{seen.push(args);return {saved:true};},save_abort:async()=>({aborted:true})}}};
  const sink=await chooseFileSink('中文.ccwa',{host});await sink.write(new Uint8Array([0,255,65]));await sink.write(new Uint8Array([66]));await sink.close({size:4,sha256:'a'.repeat(64)});
  assert.equal(seen[1].offset,0);assert.equal(seen[2].offset,3);assert.equal(seen[3].size,4);assert.deepEqual(Buffer.from(seen[1].bytes_base64,'base64'),Buffer.from([0,255,65]));
  assert.ok(seen.every(item=>!Object.hasOwn(item,'path')));
  await assert.rejects(chooseFileSink('large.bin',{host:{},size:BROWSER_SAVE_LIMIT+1}),{code:'streaming_save_required'});
});
test('full raw download reads beyond 1 MiB, preserves snapshot and rejects partial captures or changed versions',async()=>{
  const bytes=Uint8Array.from({length:1048580},(_,i)=>i%256),seen=[];let closed=null,aborts=0,written=0;
  const sink={async write(part){written+=part.length;},async close(result){closed=result;},async abort(){aborts++;}};
  const api={async readRaw(op,options){seen.push(options);const range=options.range||{start:0,end:1048576};return {bytes:bytes.slice(range.start,range.end),range:{...range,total:bytes.length},etag:'fixed',captureState:'complete'};}};
  await rawTo(api,{path:{id:'opaque'},params:{direction:'response',snapshot_id:'fixed-snapshot'}},sink,{yieldFrame:async()=>{}});
  assert.equal(written,bytes.length);assert.equal(closed.sha256,createHash('sha256').update(bytes).digest('hex'));assert.equal(seen[1].expectedETag,'fixed');assert.equal(seen[1].params.snapshot_id,'fixed-snapshot');
  const first={bytes:new Uint8Array(0),range:{start:0,end:0,total:null},etag:'partial',captureState:'partial'};
  await assert.rejects(rawTo(api,{},sink,{first}),{code:'raw_incomplete'});assert.equal(aborts,1);
  const cancel=new AbortController();cancel.abort();closed=null;await assert.rejects(rawTo(api,{},sink,{signal:cancel.signal}));assert.equal(closed,null);assert.equal(aborts,2);
});
test('management views render three languages, exact stored days, and escaped names without body logging',()=>{
  const hostile='<img onerror=alert(1)>';const base={language:'zh',authorized:true,contracts:{has:()=>true},storageSource:'source',storageDates:['2026-09-26'],storage:{data:{sources:[{source_id:'source',display_name:hostile}],days:[{source_id:'source',day:'2026-09-26',available:true,steps:4,bytes:25,state:'closed',storage_class:'hot'},{source_id:'other',day:'2026-09-26',available:true}]},next:{page:null}},usage:{data:{retention_days:14,health:{failed_count:0,dropped_count:2},operations:[{operation_id:hostile,calls:3,errors:1,truncated_responses:0,response_bytes:3,mean_elapsed_ms:1}],suggestions:[],recent:[]}},management:{phase:'review',upload:{state:'complete',filename:hostile,total:42,received:42},preview:reviewPreview('snapshots','import',preview()),download:{state:'saved',filename:hostile,total:42,received:42}}};
  assert.deepEqual(storageSelection(base),{source_id:'source',dates:['2026-09-26']});
  for(const language of ['zh','en','ja']){const state={...base,language},t=key=>ui(key,language);for(const render of [renderStorage,renderUsage,renderTransfers]){const html=render(state,t);assert.ok(!html.includes('<img'));assert.ok(!html.includes('undefined'));assert.ok(html.includes('&lt;img'));}}
});
