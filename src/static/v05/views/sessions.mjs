// feature_ids: SEQ-02, SEQ-03, SEQ-05, NFR-08
import {semanticLabel} from '../i18n/evidence.mjs';
import {escapeText as e,button} from './html.mjs';
import {renderTimeline,nodeLabel} from './timeline.mjs';
const termination=(value,t)=>{try{return t('termination_'+value);}catch{return value;}};
const busy=status=>['loading','preparing'].includes(status);
export function readStatus(status,t,action,{retained=false}={}) {
  if(!busy(status)&&!['cancelled','error'].includes(status))return '';
  const key=status==='preparing'?'preparing':status==='loading'?(retained?'refreshing':'loading'):status==='cancelled'?'read_cancelled':'failed';
  return `<div class="reading-status" role="status"><span>${t(key)}</span>${busy(status)?button(t('cancel'),action,'','class="raised"'):''}</div>`;
}
export function renderSessions(state,t,coverage) {
  const rows=state.sessions.pages.flatMap(page=>page.data.items),active=state.conversation?.data;
  const selected=state.conversationTarget||active?.session.session_id;
  const nodes=new Map([...(state.list?.pages||[]).flatMap(page=>page.data.items),(state.graph?.pages||[]).flatMap(page=>page.data.nodes)].flat().map(node=>[node.step_id,node]));
  const stepLink=id=>{const node=nodes.get(id);return button(node?nodeLabel(node,t,state).identity:`${t('record_ref')} …${id.slice(-12)}`,'turn-step',id,`class="step-link mono" data-source="${e(active.session.source_id)}" title="${e(id)}"`);};
  const unassigned=active?.unresolved_step_ids?.length?`<section class="unassigned-steps"><h3>${t('unassigned_steps')}</h3><p class="muted">${t('unassigned_notice')}</p>${active.unresolved_step_ids.map(stepLink).join('')}</section>`:'';
  const turns=active?.turns.map((turn,index)=>`<details class="turn" data-turn="${e(turn.turn_id)}" ${state.openTurns.includes(turn.turn_id)?'open':''}>
    <summary><div class="turn-meta"><span>${t('turn')} ${turn.ordinal??index+1} · ${turn.step_ids.length} ${t('steps')}</span><span class="chip">${e(semanticLabel(turn.origin,t))} / ${e(turn.end_state==='unknown'?t('turn_end_unknown'):semanticLabel(turn.end_state,t))}</span>${turn.last_termination?`<small>${t('last_termination')} · ${e(termination(turn.last_termination,t))}</small>`:''}${turn.coverage?.includes('predecessor_unresolved')?`<small class="coverage">${t('turn_predecessor_unresolved')}</small>`:''}</div><strong class="turn-preview">${e(turn.input_preview||t('turn_input_missing'))}</strong></summary><p class="muted">${t('termination_notice')}</p>
    ${button(t('local_graph'),'graph',turn.turn_id,'class="raised"')}
    <div>${turn.step_ids.map(stepLink).join('')}</div></details>`).join('');
  return `<section class="sessions"><aside class="session-directory" data-scroll="session-list" aria-busy="${busy(state.sessions.status)}">
    <form class="scope" id="session-search-form"><label class="session-search">${t('search_sessions')}<input id="session-search" type="search" maxlength="256" value="${e(state.sessionSearch)}"></label><button type="submit" class="raised">${t('search')}</button></form>
    ${readStatus(state.sessions.status,t,'sessions-cancel',{retained:rows.length>0})}${coverage(state.sessions.pages.at(-1),t)}
    ${rows.map(row=>`<button class="session-row" data-session="${e(row.session_id)}" data-source="${e(row.source_id)}" aria-current="${selected===row.session_id}"><strong>${e(row.input_preview||t('untitled'))}</strong>${row.last_input_preview&&row.last_input_preview!==row.input_preview?`<small>${t('latest')} · ${e(row.last_input_preview)}</small>`:''}<small>${e(row.client)} · ${e(new Date(row.first_seen_at).toLocaleString(state.language))}</small><small>${row.step_count} ${t('steps')} · ${row.turn_count} ${t('turns')} · ${e(row.session_id.slice(-12))}</small></button>`).join('')}
    ${!rows.length&&state.locateOrigin?`<p class="notice">${t('located_directory')}</p>${button(t('load_directory'),'load-session-directory','','class="raised"')}`:!rows.length&&!busy(state.sessions.status)?`<div class="empty">${t(state.sessions.status==='error'?'failed':state.sessions.status==='cancelled'?'read_cancelled':'empty')}</div>`:''}${state.sessions.next?button(t('more'),'sessions-more','','class="raised"'):''}</aside>
    <article class="conversation" data-scroll="conversation" aria-busy="${busy(state.conversationStatus)}">${readStatus(state.conversationStatus,t,'conversation-cancel',{retained:Boolean(active)})}
    ${active?`<header class="conversation-head"><div><h2>${e(active.session.input_preview||t('untitled'))}</h2><p class="muted">${t('graph_scope')}</p></div>${button(t('session_graph'),'graph','','class="raised"')}</header>${coverage(state.conversation,t)}${renderTimeline(state,t)}${turns}${unassigned}${state.conversation.next.page?button(t('more'),'turns-more','','class="raised"'):''}`:!busy(state.conversationStatus)?`<div class="empty"><h2>${t('choose_session')}</h2><p>${t('graph_scope')}</p></div>`:''}</article></section>`;
}
