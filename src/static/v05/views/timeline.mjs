// feature_ids: SEQ-02, SEQ-03, SEQ-05, NFR-08
import {businessLabel} from './discovery.mjs';
import {semanticLabel} from '../i18n/evidence.mjs';
import {escapeText as e, button} from './html.mjs';
export function nodeLabel(node,t,state={}) {
  const number=Number.isSafeInteger(node.ingest_seq)?`#${node.ingest_seq}`:`…${node.step_id.slice(-12)}`;
  return {identity:`${t('requests')} ${number}`,preview:node.input_preview||node.preview||t('turn_input_missing'),status:`${businessLabel(state,'request_kind',node.kind)} · ${businessLabel(state,'status',node.status)}`};
}
// Service graph relations remain evidence, never inferred by adjacency here.
export function graphModel(pages, turnId = null, windowStart = 0) {
  const unique=kind=>[...new Map(pages.flatMap(page=>page.data[kind]).map(item=>[item[`${kind==='lanes'?'lane':kind==='nodes'?'step':'relation'}_id`],item])).values()];
  const all=unique('nodes'),candidates=all.filter(node=>!turnId||node.turn_id===turnId);
  const start=Math.max(0,Math.min(Number.isSafeInteger(windowStart)?windowStart:0,Math.max(0,candidates.length-1))),nodes=candidates.slice(start,start+80);
  const visible=new Set(nodes.map(node=>node.step_id)),lanes=unique('lanes').filter(lane=>nodes.some(node=>node.lane_id===lane.lane_id));
  const edges=unique('edges').filter(edge=>visible.has(edge.from_ref.id)||visible.has(edge.to_ref.id));
  const positions=new Map(nodes.map((node,index)=>[node.step_id,{x:lanes.findIndex(lane=>lane.lane_id===node.lane_id)*232+16,y:index*90+62}]));
  return {nodes,candidates,start,end:start+nodes.length,lanes,edges,positions,width:Math.max(280,lanes.length*232),height:Math.max(220,nodes.length*90+90),loaded:all.length,total:pages.at(-1)?.data.coverage.total_steps??null};
}
export function renderTimeline(state,t) {
  const graph=state.graph;if(!graph)return '';
  const model=graphModel(graph.pages,graph.turnId,graph.windowStart);const source=state.conversation.data.session.source_id;
  const needle=(graph.search||'').trim().toLocaleLowerCase(state.language||'zh'),matches=needle?model.candidates.map((node,index)=>({node,index})).filter(({node})=>`${node.ingest_seq} ${node.step_id} ${node.input_preview||''}`.toLocaleLowerCase(state.language||'zh').includes(needle)):[];
  const busy=['loading','preparing'].includes(graph.status);
  const header=`<header><h3>${t(graph.turnId?'local_graph':'session_graph')}</h3><div>${button(t('close_graph'),'graph-close','','class="raised"')}</div></header>`;
  const status=busy?`<div class="reading-status" role="status">${t(graph.status==='preparing'?'preparing':'loading')}${button(t('cancel'),'graph-cancel','','class="raised"')}</div>`:['error','cancelled'].includes(graph.status)?`<p role="status">${t(graph.status==='error'?'failed':'read_cancelled')}</p>`:'';
  if(!graph.pages.length)return `<section class="local-graph" aria-busy="${busy}">${header}${status}</section>`;
  const edges=model.edges.map(edge=>{
    const a=model.positions.get(edge.from_ref.id),b=model.positions.get(edge.to_ref.id);if(!a||!b)return '';
    const x=a.x+100,y=a.y+62,bx=b.x+100,by=b.y;
    const path=a.x===b.x?`M${x},${y} C${x+104},${y} ${bx+104},${by} ${bx},${by}`:`M${x},${y} C${x},${y+18} ${bx},${by-18} ${bx},${by}`;
    return `<path data-from="${e(edge.from_ref.id)}" data-to="${e(edge.to_ref.id)}" d="${path}" class="relation ${edge.type==='chronological'?'chronological':''} ${edge.state==='accepted'?'':'uncertain'}" tabindex="0"><title>${e(semanticLabel(edge.type,t))} · ${e(semanticLabel(edge.state,t))} · ${e(semanticLabel(edge.confidence,t))}\n${e(JSON.stringify(edge.evidence||[]))}</title></path>`;
  }).join('');
  return `<section class="local-graph" aria-busy="${busy}">${header}${status}<p class="muted">${t('graph_count')} ${model.nodes.length} · ${t('graph_loaded')} ${model.loaded} / ${model.total??'—'}</p><p class="muted">${t('graph_legend')}</p><p>${t('graph_window')} ${model.nodes.length?model.start+1:0}–${model.end} / ${model.candidates.length} · ${t('graph_window_hint')}</p><div class="management-actions">${button(t('graph_previous'),'graph-window',String(Math.max(0,model.start-80)),`class="raised" ${model.start?'':'disabled'}`)}${button(t('graph_next'),'graph-window',String(model.start+80),`class="raised" ${model.end<model.candidates.length?'':'disabled'}`)}</div><label class="directory-search">${t('graph_find')}<input id="graph-search" type="search" value="${e(graph.search||'')}"></label>${needle?`<p>${t('loaded')} ${Math.min(20,matches.length)} / ${matches.length} ${t('steps')}</p>${matches.slice(0,20).map(({node,index})=>button(nodeLabel(node,t,state).identity+' · '+(node.input_preview||t('turn_input_missing')),'graph-window',String(Math.max(0,index-10)),'class="step-link"')).join('')||`<p>${t('graph_match_empty')}</p>`}`:''}<div class="graph-canvas" data-scroll="graph" tabindex="0"><div class="graph-surface" style="width:${model.width}px;height:${model.height}px"><svg class="graph-edges" width="${model.width}" height="${model.height}" aria-label="${t('relations')}">${edges}</svg>${model.lanes.map((lane,i)=>`<div data-graph-lane="${e(lane.lane_id)}" class="lane-label" style="left:${i*232+16}px"><small>${e(semanticLabel(lane.identity_state,t))}</small><span class="mono">${e(lane.label_ref)}</span></div>`).join('')}${model.nodes.map(node=>{const p=model.positions.get(node.step_id),label=nodeLabel(node,t,state);return `<button data-graph-step="${e(node.step_id)}" data-lane="${e(node.lane_id)}" class="graph-node" style="left:${p.x}px;top:${p.y}px" data-action="turn-step" data-value="${e(node.step_id)}" data-source="${e(source)}" title="${e(`${label.identity}\n${label.preview}\n${label.status}\n${node.step_id}`)}"><strong>${e(label.identity)} <small>${e(businessLabel(state,'status',node.status))}</small></strong><span class="node-preview">${e(label.preview)}</span></button>`;}).join('')}</div></div>${!model.nodes.length?`<p>${t('graph_not_loaded')}</p>`:''}${graph.next?button(t('more'),'graph-more','','class="raised"'):''}<details><summary>${t('relations')} (${model.edges.length})</summary>${model.edges.map(edge=>`<p class="relation-evidence"><strong>${e(semanticLabel(edge.type,t))} · ${e(semanticLabel(edge.state,t))}</strong><small class="mono">${e(edge.from_ref.id)} → ${e(edge.to_ref.id)}</small><span>${e(semanticLabel(edge.confidence,t))}</span><pre>${e(JSON.stringify(edge.evidence||[],null,2))}</pre></p>`).join('')}</details></section>`;
}
