// Review fixtures use normalized DTO values, never vendor stop reasons.
import test from 'node:test';
import assert from 'node:assert/strict';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
import {renderUpdates} from '../../../src/static/v05/views/updates.mjs';
import {renderSessions} from '../../../src/static/v05/views/sessions.mjs';
import {renderStorage,renderTransfers,renderUsage} from '../../../src/static/v05/views/management.mjs';
import {evidence} from '../../../src/static/v05/views/analysis.mjs';
import {localTime} from '../../../src/static/v05/views/clients.mjs';
import {coverageReasons} from '../../../src/static/v05/i18n/evidence.mjs';
import {panelError} from '../../../src/static/v05/views/panel-error.mjs';

const phases=['prepared','waiting_gui','waiting_service','staging','staged','saving_old','old_saved',
  'replacing','replaced','starting_service','starting_gui','rolling_back','restoring_old','restarting_old',
  'recovery_required','completed','rolled_back','aborted'];
const faults=['install_journal_invalid','install_plan_changed','install_target_changed','install_sibling_changed',
  'install_journal_changed','update_current_changed','update_helper_changed','update_stage_changed',
  'update_failed_sibling_exists','update_gui_identity_mismatch','update_helper_identity_mismatch',
  'update_helper_start_failed','update_process_stop_failed','update_worker_interrupted',
  'update_recovery_failed','update_install_failed'];

test('installation phases and recovery causes give an explanation in every language',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language),state={language,contracts:{has:()=>true},jobs:[],authorized:true,
      updates:{status:'ready',data:{current_version:'dev'}},runtime:{recording_sessions:[]}};
    for(const phase of phases){
      state.updates.data.install_phase=phase;
      const html=renderUpdates(state,t);
      assert.ok(!html.includes(`：${phase}`),`${language}: untranslated ${phase}`);
      assert.ok(html.includes(t('update_install_'+phase)));
    }
    for(const code of faults){
      const html=panelError({code},state,t);
      assert.ok(!html.includes(t('fault_unknown')),`${language}: missing explanation for ${code}`);
      assert.ok(html.includes(`(${code})`),'diagnostic code is retained');
    }
    state.updates.data={current_version:'dev',install_phase:'aborted',install_error:'update_backup_invalid'};
    const archived=renderUpdates(state,t);
    assert.ok(archived.includes(t('update_install_aborted')));
    assert.ok(!archived.includes('class="error"'),'archived history is not a current failure');
    assert.ok(archived.includes('<details'),'the archived cause remains inspectable');
  }
});

test('turn summaries translate every normalized termination and use a singular ordinal label',()=>{
  for(const language of ['zh','en','ja'])for(const reason of ['normal','tool_call','length','safety','interrupted','unknown']){
    const t=key=>ui(key,language),state={language,sessions:{pages:[],status:'idle'},openTurns:[],
      conversation:{data:{session:{session_id:'s',source_id:'source'},turns:[{turn_id:'t',ordinal:1,
        step_ids:[],origin:'human',end_state:'unknown',last_termination:reason}]},next:{page:null}}};
    const html=renderSessions(state,t,()=> '');
    assert.ok(html.includes(t('termination_'+reason)),`${language}: ${reason}`);
    assert.ok(!html.includes('Turns 1'));
    assert.ok(html.includes(t('termination_notice')));
  }
});

test('storage dates translate provenance and state; rebuild completion remains visible',()=>{
  for(const language of ['zh','en','ja']){
    const t=key=>ui(key,language),state={language,authorized:true,contracts:{has:()=>true},storageSource:'s',storageDates:[],
      storage:{data:{sources:[],days:[{source_id:'s',day:'2026-09-29',steps:1,bytes:10,storage_class:'local',state:'ready',available:true}]},next:{page:null}}};
    const html=renderStorage(state,t);
    assert.ok(!html.includes('local · ready'));
    assert.ok(html.includes(t('storage_local'))&&html.includes(t('storage_state_ready')));
    assert.ok(renderTransfers({management:{rebuildState:'complete'}},t).includes(t('rebuild_complete')));
  }
});

test('R2-L5: empty evidence renders nothing instead of raw braces',()=>{
  for(const empty of [null,undefined,{},[]])assert.equal(evidence(empty,ui),'');
  assert.ok(evidence({port:80},ui).includes('80'));
});

test('R2-L5: health and history times use the local calendar, never raw ISO',()=>{
  const micro='2026-09-29T01:27:13.123456+00:00';
  for(const language of ['zh','en','ja']){
    const text=localTime(micro,language);
    assert.ok(!text.includes('T')&&!text.includes('+00:00'),`${language}: ${text}`);
  }
  assert.equal(localTime('not-a-date','zh'),'not-a-date');
  assert.equal(localTime(null,'zh'),'—');
});

test('R2-L5: usage suggestions label question ids instead of showing them bare',()=>{
  const data={retention_days:30,operations:[],health:{failed_count:0,dropped_count:0},
    suggestions:[{operation_id:'tools.get',question_ids:['Q-06'],signal:'truncated',count:2,suggestion:'x'}],recent:[]};
  const html=renderUsage({language:'en',authorized:true,usage:{data}},key=>ui(key,'en'));
  assert.ok(html.includes(ui('suggest_question_ids','en')));
  assert.ok(html.includes('Q-06'));
});

test('R2-M10: turn coverage reasons translate in every language',()=>{
  const reasons=['predecessor_unresolved','context_break','initial_input','content_unavailable','tool_result_continuation'];
  for(const language of ['zh','en','ja']){
    const text=coverageReasons(reasons,key=>ui(key,language));
    for(const reason of reasons)assert.ok(!text.includes(reason),`${language}: raw ${reason}`);
  }
});
