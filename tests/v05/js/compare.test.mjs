import test from 'node:test';
import assert from 'node:assert/strict';
import {comparisonSelection,comparisonCandidate,comparisonReplace,comparisonParams} from '../../../src/static/v05/core/compare.mjs';
import {renderCompare} from '../../../src/static/v05/views/compare.mjs';
import {createAnalysisController} from '../../../src/static/v05/services/analysis.mjs';
import {createContracts} from '../../../src/static/v05/services/contracts.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {guide,operation,object,envelope} from './support.mjs';
const candidate=(id,type='step')=>({id,type,label:'<img onerror=x>',source:'source'});
test('A/B selection never silently replaces either side and snapshot references are explicit',()=>{
  let value=comparisonSelection();assert.throws(()=>comparisonParams(value));value=comparisonCandidate(value,candidate('st_A'));value=comparisonCandidate(value,candidate('snap','prompt_snapshot'));
  assert.deepEqual(comparisonParams(value),{a:'st_A',b:'snapshot:snap',part:'system',normalize:true});const same=comparisonCandidate(value,candidate('st_A'));assert.equal(same,value);
  const next=comparisonCandidate(value,candidate('st_C'));assert.equal(next.a.id,'st_A');assert.equal(next.b.id,'snap');assert.equal(next.pending.id,'st_C');assert.throws(()=>comparisonReplace(next,'third'));
  assert.equal(comparisonReplace(next,'b').b.id,'st_C');assert.equal(value.b.id,'snap');
});
test('comparison separates normalized equality, raw changes, both original directories and special characters in three languages',()=>{
  const a=candidate('st_A'),b=candidate('snap','prompt_snapshot'),text='<img onerror=x>';
  const result={alignment_limits:['line_count'],a_ref:'st_A',b_ref:'snapshot:snap',part:'system',normalization_version:'rule-1',raw_equal:false,normalized_equal:true,sections:{a:1,b:0},section_links:{a:'/api/compare?cursor=a',b:null},changes:[{kind:'change',operation:'replace',a_start:0,a_end:1,b_start:0,b_end:1,a_text:text,b_text:'new'}],special_characters:[{kind:'special_character',side:'a',offset_chars:0,character:'А',code_point:'U+0410',name:'CYRILLIC CAPITAL LETTER A',looks_like:'A'}]};
  for(const language of ['zh','en','ja']){const t=key=>ui(key,language),state={comparison:{...comparisonSelection(),a,b},analysis:{compare:{status:'ready',pages:[envelope(result)]}},compareParts:{}};let html=renderCompare(state,t);assert.ok(html.includes(t('compare_limited')));assert.notEqual(t('compare_limited'),'compare_limited');assert.ok(!html.includes('<img'));assert.ok(html.includes('compare-sections'));assert.ok(html.includes('U+0410'));assert.ok(html.includes(t('compare_show_raw')));assert.ok(!html.includes('diff-side a'));state.comparison.showRaw=true;html=renderCompare(state,t);assert.ok(html.includes('diff-side a'));assert.ok(html.includes('&lt;img'));assert.ok(!html.includes('undefined'));}
});
test('snapshot original paging refuses skipped Unicode offsets and changed object paths',async()=>{
  const registry=createContracts(guide([operation('snapshots.part','GET','/api/snapshots/{id}/parts/{part}',{params_schema:object({cursor:{type:'string'}},[]),output_schema:{type:'object'}})]));
  for(const mode of ['good','offset','path','premature']){
    const controller=createAnalysisController({contracts:registry,operation:'snapshots.part',origin:'http://localhost',watchJob(){},api:{async read(_,options){const next=Boolean(options.params.cursor);return {...envelope({text:next?(mode==='premature'?'':'B'):'A😀',offset_chars:next?(mode==='offset'?3:2):0,length_chars:next?(mode==='premature'?0:1):2,total_chars:3,truncated:!next,next_offset_chars:next?null:2}),next:{page:next?null:`/api/snapshots/${mode==='path'?'other':'one'}/parts/0?cursor=next`,parts:[]}};}}});
    await controller.run({path:{id:'one',part:'0'}});await controller.more();assert.equal(controller.snapshot().status,mode==='good'?'ready':'error');assert.equal(controller.snapshot().pages.length,mode==='good'?2:1);
  }
});


test('comparison system content labels are distinct from operating-system appearance',()=>{
  for(const [language,label] of [['zh','系统指令'],['en','System instructions'],['ja','システム指示']]){
    const html=renderCompare({comparison:comparisonSelection(),analysis:{}},key=>ui(key,language));
    assert.ok(html.includes(`<option value="system" selected>${label}</option>`));
    assert.notEqual(ui('theme_system',language),label);
  }
});
