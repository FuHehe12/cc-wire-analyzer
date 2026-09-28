// Reconstructed historical records must never imply missing bytes are exact.
import test from 'node:test';
import assert from 'node:assert/strict';
import {reader,coverage} from '../../../src/static/v05/views/workspace.mjs';
import {fidelityBadge,fidelityNotice} from '../../../src/static/v05/views/fidelity.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {envelope} from './support.mjs';
const step={fidelity:'reconstructed',limitations:['from_0.4','http_bytes_not_recorded','arrival_times_not_recorded','<img onerror=bad()>']};
test('legacy evidence remains explicit in each reader and exact raw save is disabled in all languages',()=>{
  const ref={id:'st_legacy',source_id:'source'},detail={ref,outlineKey:'outline',part:null,status:'ready'};
  const state={language:'zh',readers:{preview:detail,request:detail,response:detail},cache:{get:()=>({data:{step,parts:[]}})},controllers:Object.fromEntries(['preview','request','response'].map(pane=>[pane,{loadedText:()=>''}])),contracts:{has:()=>false}};
  for(const language of ['zh','en','ja']){const t=key=>ui(key,language);
    assert.ok(fidelityBadge(step,t).includes(t('legacy_reconstructed')));
    assert.equal(fidelityNotice({fidelity:'exact',limitations:[]},t),'');
    for(const pane of ['preview','request','response']){const html=reader({...state,language},pane,t);assert.ok(html.includes(t('legacy_http_missing')));assert.match(html,/data-action="raw"[^>]*disabled/);assert.ok(!html.includes('<img'));assert.ok(html.includes('&lt;img'));}
  }
});
test('coverage explains an unfinished scan without claiming zero pending means full coverage',()=>{
  const page=envelope();page.coverage={...page.coverage,complete:false,reasons:['scan_pending','<unrecognized>']};
  for(const language of ['zh','en','ja']){const t=key=>ui(key,language),html=coverage(page,t);assert.ok(html.includes(t('coverage_scan_pending')));assert.ok(!html.includes('scan_pending'));assert.ok(!html.includes(t('pending_records')+' 0'));assert.ok(html.includes('&lt;unrecognized&gt;'));}
});
