// feature_ids: REC-09, APP-03, NFR-04, NFR-10
import {escapeText as e,button} from './html.mjs';
import {faultText} from '../i18n/faults.mjs';
export function recordingLabel(runtime,t) {
  if(!runtime)return t('offline');
  const state=runtime.recording_state;
  if(!['stopped','starting','recording','stopping','faulted'].includes(state))return t('recording_unknown');
  return t(['starting','stopping','faulted'].includes(state)?`recording_${state}`:state==='recording'?'recording':'stopped');
}
export function recordingWarning(runtime,t) {
  const health=runtime?.health||{},capture=health.capture||{},messages=[];
  if(health.recording==='degraded')messages.push(`<strong>${t('recording_degraded')}</strong> ${t('failed_records')} ${capture.failed_count??'—'} · ${t('dropped_records')} ${capture.dropped_count??'—'}${capture.last_error?`<p>${e(faultText(capture.last_error,t))}</p>`:''}`);
  if(['external_change','retry_required'].includes(health.restore?.status))messages.push(t(`restore_${health.restore.status}`));
  const clients=health.clients||{};
  const codes=clients.errors??(clients.last_error?[clients.last_error]:[]);
  for(const code of codes){
    if(code==='launch_cleanup_unresolved')continue;
    const detail=e(faultText(code,t));
    messages.push(code==='client_observation_failed'?detail:t('client_start_failed')+' · '+detail);
  }
  const cleanup=codes.includes('launch_cleanup_unresolved')?`<div class="notice" role="status">${e(t('fault_launch_cleanup_unresolved'))}</div>`:'';
  const warnings=(health.upstreams||[]).flatMap(item=>item.warnings||[]);
  const error=messages.length?`<div class="error" role="alert">${messages.map(text=>`<div>${text}</div>`).join('')}${button(t('inspect_connection'),'view','connect','class="raised"')}</div>`:'';
  const warning=warnings.includes('loopback_upstream')?`<div class="notice" role="status">${t('fault_loopback_upstream')}</div>`:'';
  return error+warning+cleanup;
}
export function renderRuntime(state,t) {
  const runtime=state.runtime,system=state.system?.data;
  return `<section class="form-sheet"><header class="management-actions"><h2>${t('runtime_details')}</h2>${button(t('refresh'),'system-refresh','','class="raised"')}</header>${recordingWarning(runtime,t)}${runtime?`<p>${e(runtime.version)} · ${recordingLabel(runtime,t)}</p><p>${t('active_connections')} ${runtime.active_connections} · ${t('active_lines')} ${runtime.active_lines}</p><small class="mono">${t('service_instance')} ${e(runtime.instance_id)} · PID ${runtime.pid} · ${runtime.port}</small>${runtime.previous_exit?`<p>${t('previous_exit')} · ${t(`exit_${runtime.previous_exit.reason}`)} · ${e(runtime.previous_exit.at)}</p>`:''}<details><summary>${t('diagnostic_details')}</summary><pre>${e(JSON.stringify(runtime.health,null,2))}</pre></details>`:''}
  ${state.authorized&&state.contracts.has('ui.service.stop')?`<p>${t('service_stop_note')}</p>${button(t('service_stop'),'service-stop','','class="raised" '+(state.serviceDraining?'disabled':''))}`:''}${state.systemStatus==='loading'?`<p role="status">${t('loading')}</p>`:''}${system?`<dl>${['home','logs','discovery_home'].map(key=>`<dt>${t('system_'+key)}</dt><dd class="mono">${e(system[key])}</dd>`).join('')}</dl><p>${e(system.platform)} · Python ${e(system.python_version)} · SQLite ${e(system.sqlite_version)}</p><h3>${t('system_instances')}</h3>${system.truncated?`<p class="coverage">${t('system_truncated')}</p>`:''}<div class="table-scroll"><table class="data-table"><thead><tr>${['service_instance','state','system_recording_state','active_connections','active_lines','system_version','system_port'].map(key=>`<th>${t(key)}</th>`).join('')}</tr></thead><tbody>${system.instances.map(instance=>`<tr><td class="mono">${e(instance.instance_id)}${instance.current?` · ${t('system_current')}`:''}</td><td>${t('system_'+instance.status)}</td><td>${instance.recording_state?recordingLabel(instance,t):'—'}</td><td>${instance.active_connections??'—'}</td><td>${instance.active_lines??'—'}</td><td>${e(instance.version??'—')}</td><td>${instance.port}</td></tr>`).join('')}</tbody></table></div>`:!state.authorized?`<p>${t('desktop_needed')}</p>`:''}</section>`;
}
