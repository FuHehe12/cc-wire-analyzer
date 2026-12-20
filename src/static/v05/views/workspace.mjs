// feature_ids: APP-02, PRO-05, SEQ-05, NFR-08
// Only escaped text enters this template; recorded HTML is never interpreted.
import {ui} from '../i18n/workspace.mjs';
import {renderDisplaySettings} from './display.mjs';
import {renderRequestTable} from './request-table.mjs';
import {jobModel} from './models.mjs';
import {escapeText, button} from './html.mjs';
import {renderSessions,readStatus} from './sessions.mjs';
import {rowWindow} from './window.mjs';
import {visibleParts} from './parts.mjs';
import {renderContinuous} from './continuous.mjs';
import {renderSnapshots} from './snapshots.mjs';
import {renderTransfers,renderUsage,renderStorage} from './management.mjs';
import {renderModelSettings,renderModelReview} from './models-settings.mjs';
import {renderModelResults} from './model-results.mjs';
import {renderUpdates} from './updates.mjs';
import {renderRetention} from './retention.mjs';
import {renderScope,renderNewRecords,businessLabel,sourceLabel} from './discovery.mjs';
import {renderClients} from './clients.mjs';
import {renderCompare,comparePick} from './compare.mjs';
import {renderTools} from './tools.mjs';
import {renderAnalysis,analysisViews} from './analysis.mjs';
import {coverageReasons} from '../i18n/evidence.mjs';
import {fidelityBadge,fidelityNotice,isReconstructed} from './fidelity.mjs';
import {formatContent} from '../render/format.mjs';
import {parameterExplanation} from '../i18n/parameters.mjs';
import {inlineError} from './errors.mjs';
import {renderReview} from './review.mjs';
import {renderAnnotation} from './annotations.mjs';
import {renderSpecial} from './special.mjs';
import {renderConnections,renderRecordingPreferences} from './connections.mjs';
import {renderRuntime,recordingLabel,recordingWarning} from './runtime.mjs';
import {navGroups,navGroup,analysisTabs,setupViews} from '../core/navigation-groups.mjs';
const scopedViews=['requests','sessions',...analysisViews,'tools','compare'];
export {escapeText, button} from './html.mjs';
const option = (value, label, current) => `<option value="${escapeText(value)}" ${value === current ? 'selected' : ''}>${escapeText(label)}</option>`;
export function recordingOwners(state) {
  const t=key=>ui(key,state.language),sessions=state.runtime?.recording_sessions||[];
  return sessions.length?`<details class="recording-owners"><summary>${t('owner')} · ${sessions.length}</summary><div class="recording-owners-pop">${sessions.map(session=>`<p><strong>${session.control_session_id===state.controllerId?t('this_window'):session.control_session_id.startsWith('agent_shared:')?'Agent':t('other_controller')}</strong> · ${session.line_ids.length} ${t('lines')}<br><small class="mono">${escapeText(session.control_session_id)}</small></p>`).join('')}</div></details>`:'';
}
export function coverage(page, t) { return page && (!page.coverage.complete || page.coverage.pending > 0) ? `<div class="coverage-note" role="status">${t(page.coverage.complete?'scan_complete':'scan_incomplete')}${page.coverage.pending?` · ${t('pending_records')} ${page.coverage.pending}`:''}${page.coverage.reasons?.length?` · ${escapeText(coverageReasons(page.coverage.reasons,t))}`:''}</div>` : ''; }
function preferences(state, t) {
  return `<div class="preferences"><label>${t('language')}<select id="ui-language">${[['zh', '中文'], ['en', 'English'], ['ja', '日本語']].map(([v,l]) => option(v,l,state.language)).join('')}</select></label><label>${t('theme')}<select id="ui-theme">${['light','dark','system'].map(v=>option(v,t(v==='system'?'theme_system':v),state.appearance)).join('')}</select></label><label>${t('scale')}<select id="ui-scale">${[80,90,100,110,125,150,175].map(v=>option(String(v),`${v}%`,String(state.scale))).join('')}</select></label></div>`;
}

function requests(state, t) {
  const rows = state.list.pages.flatMap(page => page.data.items);
  const window=rowWindow(rows.length,state.tableScroll||0,{compact:30,standard:36,comfortable:42}[state.density]||36,state.tableHeight||600);
  const side=state.splitMode==='side';
  const splitBtn=button(t(side?'split_vertical':'split_horizontal'),'split-orientation','',`class="raised" aria-pressed="${side}"`);
  return `<section class="split ${side?'split-side':''}"><div class="records" data-scroll="requests" tabindex="0" aria-label="${t('requests')}"><div class="list-head"><span>${rows.length} ${t('loaded')} · ${t('ingest')}</span>${coverage(state.list.pages.at(-1),t)}<span class="list-head-actions">${splitBtn}${renderNewRecords(state,t)}</span></div>${readStatus(state.list.status,t,'list-cancel',{retained:rows.length>0})}${rows.length?renderRequestTable(rows,window,state,t):['loading','preparing','error','cancelled'].includes(state.list.status)?'':`<div class="empty">${t('empty')}</div>`}${state.list.next?button(t('more'),'list-more','','class="raised"'):''}</div><div class="divider" data-divider="split" role="separator" aria-orientation="${side?'vertical':'horizontal'}" title="${escapeText(t('drag_resize'))}"></div>${reader(state,'preview',t)}</section>`;
}
export function reader(state, pane, t) {
  if(!state.readerDisplay?.[pane]?.directory)return renderContinuous(state,pane,t);
  return directoryReader(state,pane,t).replace('<header class="reader-header">',`<header class="reader-header">${button(t('continuous_reading'),'reader-mode',pane,'class="raised"')}`);
}
function directoryReader(state, pane, t) {
  const detail=state.readers[pane];
  if(detail?.ref&&state.selected&&(detail.ref.id!==state.selected.id||detail.ref.source_id!==state.selected.source_id))return `<section class="reader-sheet"><div class="empty">${t('loading')}</div></section>`;
  if(!detail?.ref)return `<section class="reader-sheet"><div class="empty">${t('choose')}</div></section>`;
  const outline=state.cache.get(detail.outlineKey); const parts=outline?.data.parts||[];
  const directory=visibleParts(parts,state.partSearch?.[pane]||'',state.language);
  let text=''; try {text=state.controllers[pane].loadedText();}catch{text='';}
  const display=state.readerDisplay?.[pane]||{},formatted=formatContent(text,{...display,complete:detail.complete}),hidden=['encrypted','redacted','signature'].includes(detail.part?.visibility);
  return `<section class="reader-sheet" aria-label="${t(pane==='preview'?'quick':pane)}"><header class="reader-header"><strong class="reader-title">${t(pane==='preview'?'quick':pane)}</strong><div class="reader-actions">${pane==='preview'?button(t('full'),'full','','class="raised"'):''}${button(t('raw'),'raw',pane,`class="raised" ${isReconstructed(outline?.data.step)?`disabled title="${escapeText(t('reconstructed_no_raw'))}"`:''}`)}${comparePick(state,t,'step:'+pane)}${pane==='request'&&state.authorized&&state.contracts.has('ui.snapshots.create')?button(t('snapshot_instructions'),'snapshot-instructions',pane,'class="raised"'):''}</div></header>${fidelityNotice(outline?.data.step,t)}${inlineError(detail.error,state,t)}<div class="reader-body"><nav class="part-tree" data-scroll="directory-${pane}" aria-label="${t('choose_part')}"><label class="directory-search">${t('search_parts')}<input id="part-search-${pane}" type="search" value="${escapeText(state.partSearch?.[pane]||'')}"></label><p class="muted">${t('directory_count')} ${parts.length} · ${t(detail.outlineStatus==='ready'&&!detail.outlineNext?'directory_complete':'directory_partial')}</p>${readStatus(detail.outlineStatus,t,'directory-cancel',{retained:parts.length>0}).replace('data-value=""',`data-value="${pane}"`)}${directory.map(({part,index,label})=>`<button type="button" data-action="part" data-value="${pane}:${index}" aria-label="${escapeText(`${label.identity} ${label.preview} ${label.size}`)}" aria-current="${detail.part?.part_id===part.part_id&&detail.part?.field===part.field}"><span>${escapeText(label.identity)}</span>${label.preview?`<small class="part-preview">${escapeText(label.preview)}</small>`:''}<small>${escapeText(label.size)}</small></button>`).join('')}${detail.outlineNext?button(t('directory_more'),'directory-more',pane,`class="raised" ${detail.outlineStatus==='loading'?'disabled':''}`):''}</nav><div class="paper-well" data-scroll="reader-${pane}"><article class="paper"><h2>${escapeText(detail.part?.role?businessLabel(state,'role',detail.part.role):detail.part?.kind?businessLabel(state,'content_kind',detail.part.kind):t('code'))}</h2>${detail.part?.visibility?`<p class="coverage">${t('visibility_'+detail.part.visibility)}</p>`:''}${detail.part?.parameter_path?`<p><code>${escapeText(detail.part.parameter_path)}</code> · ${t(detail.part.parameter_known?'parameter_known':'parameter_unknown')}</p><p>${escapeText(parameterExplanation(detail.part,state.language,t))}</p>`:''}${detail.part?.source_refs?`<details><summary>${t('source_refs')} · ${detail.part.source_refs.length} / ${detail.part.source_refs_total}</summary>${detail.part.source_refs_truncated?`<p>${t('refs_partial')}</p>`:''}<pre>${escapeText(JSON.stringify(detail.part.source_refs,null,2))}</pre></details>`:''}<div class="reader-format">${button(t('format_json'),'reader-format',pane,`class="raised" aria-pressed="${Boolean(display.json)}"`)}${button(t('show_invisible'),'reader-invisible',pane,`class="raised" aria-pressed="${Boolean(display.invisible)}"`)}</div>${formatted.reason?`<p class="coverage">${t(formatted.reason)}</p>`:''}${formatted.transformed?`<p class="muted">${t('format_selection_notice')}</p>`:''}${detail.part?.completeness&&detail.part.completeness!=='complete'?`<p class="coverage">${t('reader_incomplete')} · ${escapeText(detail.part.completeness)}</p>`:''}${hidden?`<p>${t('visibility_'+detail.part.visibility)}</p>`:detail.status==='loading'&&!text?`<div class="empty">${t('loading')}</div>`:text?`<pre ${formatted.transformed?'':`data-reader-pane="${pane}"`}><span>${escapeText(formatted.text)}</span></pre>`:`<div class="empty">${detail.error?'':detail.status==='cancelled'?t('read_cancelled'):parts.length?t('choose_part'):t('no_parts')}</div>`}${detail.part?`<div class="read-controls"><small>${t('loaded')} ${detail.readChars} / ${detail.totalChars??'—'}</small>${detail.next?button(t('more'),'part-more',pane,'class="raised"'):''}${button(t('copy'),'copy',pane,'class="raised"')}${!hidden&&state.authorized&&state.contracts.has('ui.translate')?button(t('translate'),'model-review',`translate:${pane}`,'class="raised"'):''}${!hidden&&state.authorized&&state.contracts.has('ui.explain')?button(t('explain'),'model-review',`explain:${pane}`,'class="raised"'):''}${state.authorized&&state.contracts.has('ui.snapshots.create')?button(t('snapshot_part'),'snapshot-part',pane,'class="raised"'):''}${state.copying===pane?button(t('cancel'),'copy-cancel',pane,'class="raised"'):button(t('copy_full'),'copy-full',pane,'class="raised"')}</div>`:''}</article></div></div></section>`;
}
function panorama(state,t) {
  return `<section class="panorama"><header class="panorama-head"><div><h1>${t('panorama')}</h1><small class="mono">${escapeText(state.selected?.id)}</small></div><div class="management-actions">${button(t('refresh'),'refresh','','class="raised"')}${state.authorized&&state.contracts.has('ui.annotation.get')?button(t('recording_note'),'annotation-open','','class="raised"'):''}${state.cache.get(state.readers.preview?.outlineKey)?.data.step.session_id?button(t('locate_conversation'),'locate-conversation','','class="raised"'):''}${button(t('back'),'back','','class="raised"')}</div></header>${renderAnnotation(state,t)}${renderSpecial(state.cache.get(state.readers.preview?.outlineKey)?.data.special,t)}<div class="panorama-columns">${reader(state,'request',t)}${reader(state,'response',t)}</div></section>`;
}
function connect(state,t) {return `<section class="page">${state.contracts.has('clients.list')?renderClients(state,t):''}${renderConnections(state,t)}</section>`;}
function settings(state,t) {
  return `<section class="page" data-scroll="settings"><section class="form-sheet"><h2>${t('general_settings')}</h2><p>${state.authorized?'':t('desktop_needed')}</p>${preferences(state,t)}<div class="preferences"><label>${t('density')}<select id="ui-density">${['compact','standard','comfortable'].map(v=>option(v,t(v),state.density)).join('')}</select></label><label>${t('body_size')}<select id="ui-body-size">${[13,16,20].map(v=>option(String(v),`${v}px`,String(state.bodySize))).join('')}</select></label></div><p class="muted">${state.preferenceError?t('preferences_unsaved'):state.preferenceDirty?t('loading'):state.settingsSaved?t('saved'):''}</p>${renderDisplaySettings(state,t)}${state.preferenceError?`${button(t('preferences_retry'),'preferences-retry','','class="raised"')}${button(t('preferences_restore'),'preferences-restore','','class="raised"')}`:''}</section>${renderRecordingPreferences(state,t)}${renderRuntime(state,t)}${renderRetention(state,t)}${renderUpdates(state,t)}${renderModelSettings(state,t)}</section>`;
}
function jobs(state,t) {
  const id=state.inspectedJobId,rows=id?state.jobs.filter(job=>job.job_id===id):state.jobs;
  const back=id&&state.authorized&&state.contracts.has('ui.jobs.list')?button(t('all_jobs'),'view','jobs','class="raised"'):'';
  const empty=id?(state.error?'':t('loading')):t('no_jobs');
  return `<section class="page">${back}${rows.length?rows.map(job=>{const model=jobModel(job,state.contracts,state.language,{uiSession:state.authorized});return `<article class="form-sheet"><strong>${escapeText(job.operation_id)}</strong><p>${escapeText(model.label)} · ${job.completed_units} / ${job.total_units??'—'} ${escapeText(job.unit)}</p><small class="mono">${escapeText(job.job_id)}</small><div>${state.authorized&&state.contracts.has('ui.model.results')&&['ui.model.test','ui.translate','ui.explain'].includes(job.operation_id)&&!['prepare','queued'].includes(job.phase)?button(t('model_results'),'model-result-open',job.job_id,'class="raised"'):''}${model.cancel.enabled?button(t('cancel_job'),'job-cancel',job.job_id,'class="raised"'):''}${model.retry.enabled?button(t('retry_job'),'job-retry',job.job_id,'class="raised"'):''}${job.state==='succeeded'&&job.result_ref?.kind==='download'&&state.authorized?button(t('download'),'job-download',job.job_id,'class="raised"'):''}${job.state==='succeeded'&&['snapshot_import_preview','storage_import_preview'].includes(job.result_ref?.kind)?button(t('view_preview'),'job-preview',job.job_id,'class="raised"'):''}</div>${job.error?`<p class="error">${escapeText(job.error.code||'')} · ${escapeText(job.error.message||'')}</p>`:''}</article>`;}).join(''):`<div class="empty">${empty}</div>`}</section>`;
}
function subnav(views,state,t,label){return `<nav class="subnav" aria-label="${label}">${views.map(view=>button(t(view==='settings'?'general_settings':['snapshots','connect','data','jobs'].includes(view)?view:`${view}_view`),'view',view,`aria-pressed="${state.view===view||(view==='jobs'&&state.view==='model-result')}"`)).join('')}</nav>`;}
function topbar(state,t){
  const group=navGroup(state.view),recording=state.runtime?.recording_state==='recording';
  const control=state.authorized?(recording?button(t('stop'),'stop','','class="danger-btn"'):`${button(state.lines?.length?t('start_recording'):t('quick_connect'),state.lines?.length?'quick-start-recording':'view',state.lines?.length?'':'connect','class="primary"')}${button(t('stop'),'stop','','class="subtle-btn"')}`):`<small class="chip">${t('read_only')}</small>`;
  return `<header class="topbar"><div class="brand"><span class="brandmark">≋</span><strong>CC Wire Analyzer</strong></div><nav class="navigation" aria-label="${t('navigation')}">${button('‹','history-back','',`class="icon" aria-label="${t('history_back')}" title="${t('history_back')}" ${state.historyInfo?.back?'':'disabled'}`)}${button('›','history-forward','',`class="icon" aria-label="${t('history_forward')}" title="${t('history_forward')}" ${state.historyInfo?.forward?'':'disabled'}`)}${navGroups.map(name=>button(t('nav_'+name),'view',name,`aria-current="${group===name?'page':'false'}"`)).join('')}</nav><div class="runtime-status"><span class="runtime-pill ${recording?'is-recording':''}"><span data-runtime-dot class="dot ${recording?'recording':''}"></span><span data-runtime-label>${recordingLabel(state.runtime,t)}</span></span><div data-recording-owners>${recordingOwners(state)}</div>${control}</div></header>`;
}
// Replacing a focused number input can select its entire value in WebKit.
// Update only the draft feedback and any affected install controls.
export function refreshRetentionEdit(root,state) {
  const status=root.querySelector('#retention-form [role="status"]');
  if(!status)return false;
  const t=key=>ui(key,state.language);
  status.textContent=state.retention.dirty?t('dirty'):'';
  root.querySelector('#retention-preview')?.remove();
  if(state.updates?.data?.sha256_verified){
    const panel=root.querySelector('[data-action="update-review"]')?.closest('.form-sheet');
    if(panel)panel.outerHTML=renderUpdates(state,t);
  }
  return true;
}
export function renderWorkspace(state) {
  const t=key=>ui(key,state.language),group=navGroup(state.view); const content=state.full?panorama(state,t):state.view==='compare'?renderCompare(state,t):state.view==='tools'?renderTools(state,t):analysisViews.includes(state.view)?renderAnalysis(state,t):state.view==='model-result'?renderModelResults(state,t):state.view==='data'?`<section class="page">${renderStorage(state,t)}${renderUsage(state,t)}</section>`:state.view==='connect'?connect(state,t):state.view==='settings'?settings(state,t):state.view==='jobs'?jobs(state,t):state.view==='snapshots'?renderSnapshots(state,t):state.view==='sessions'?renderSessions(state,t,coverage):requests(state,t);
  const head=state.full?'':`${scopedViews.includes(state.view)?renderScope(state,t):''}${group==='analysis'?subnav(analysisTabs(state.contracts),state,t,t('nav_analysis')):group==='setup'?subnav(setupViews,state,t,t('nav_setup')):''}`;
  return `<div class="workbench" ${state.review||state.modelReview?'inert':''}>${topbar(state,t)}<div data-recording-warning>${recordingWarning(state.runtime,t)}</div>${state.error?`<div class="error" role="alert">${escapeText(state.error)}${state.recovery?button(state.recovery.label,'recover','','class="raised"'):''}</div>`:''}${state.notice?`<div class="notice" role="status">${escapeText(state.notice)}</div>`:''}<main id="main" tabindex="-1" class="main-area">${renderTransfers(state,t)}${state.locateOrigin?`<div class="notice">${button(t('return_location'),'locate-return','','class="raised"')}</div>`:''}${head}${content}</main><footer class="statusbar"><span>${t('data_source')} · ${escapeText(sourceLabel(state,t))} · ${state.view==='sessions'?state.sessions.pages.reduce((n,p)=>n+p.data.items.length,0):state.list.pages.reduce((n,p)=>n+p.data.items.length,0)} ${t('loaded')}</span><span>${state.authorized?'UI':'READ'} · ${escapeText(state.runtime?.version||'0.5')}</span><a href="/view" target="_blank" rel="noopener noreferrer">${t('api_browser')}</a></footer></div>${renderModelReview(state,t)}${renderReview(state.review,t)}`;
}
