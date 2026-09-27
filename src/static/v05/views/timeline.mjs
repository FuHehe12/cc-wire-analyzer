// feature_ids: SEQ-02, SEQ-03, SEQ-05, NFR-08
import {escapeText as e, button} from './html.mjs';
// Service graph relations remain evidence, never inferred by adjacency here.
export function graphModel(pages, turnId = null) {
  const unique=kind=>[...new Map(pages.flatMap(page=>page.data[kind]).map(item=>[item[`${kind==='lanes'?'lane':kind==='nodes'?'step':'relation'}_id`],item])).values()];
  const all=unique('nodes'),nodes=all.filter(node=>!turnId||node.turn_id===turnId);
  const visible=new Set(nodes.map(node=>node.step_id)),lanes=unique('lanes').filter(lane=>nodes.some(node=>node.lane_id===lane.lane_id));
  const edges=unique('edges').filter(edge=>visible.has(edge.from_ref.id)||visible.has(edge.to_ref.id));
  const positions=new Map(nodes.map((node,index)=>[node.step_id,{x:lanes.findIndex(lane=>lane.lane_id===node.lane_id)*232+16,y:index*90+62}]));
  return {nodes,lanes,edges,positions,width:Math.max(280,lanes.length*232),height:Math.max(220,nodes.length*90+90),loaded:all.length,total:pages.at(-1)?.data.coverage.total_steps??null};
}
export function renderTimeline(state,t) {
  const graph=state.graph;if(!graph)return '';
  const model=graphModel(graph.pages,graph.turnId);const source=state.conversation.data.session.source_id;
  const edges=model.edges.map(edge=>{
    const a=model.positions.get(edge.from_ref.id),b=model.positions.get(edge.to_ref.id);if(!a||!b)return '';
    const x=a.x+100,y=a.y+62,bx=b.x+100,by=b.y;
    const path=a.x===b.x?`M${x},${y} C${x+104},${y} ${bx+104},${by} ${bx},${by}`:`M${x},${y} C${x},${y+18} ${bx},${by-18} ${bx},${by}`;
    return `<path d="${path}" class="relation ${edge.type==='chronological'?'chronological':''} ${edge.state==='accepted'?'':'uncertain'}" tabindex="0"><title>${e(edge.type)} · ${e(edge.state)} · ${e(edge.confidence)}\n${e(JSON.stringify(edge.evidence||[]))}</title></path>`;
  }).join('');
  return `<section class="local-graph"><header><h3>${t(graph.turnId?'local_graph':'session_graph')}</h3><div>${button(t('close_graph'),'graph-close','','class="raised"')}</div></header><p class="muted">${t('graph_count')} ${model.nodes.length} · ${t('graph_loaded')} ${model.loaded} / ${model.total??'—'}</p><p class="muted">${t('graph_legend')}</p><div class="graph-canvas" data-scroll="graph" tabindex="0"><div class="graph-surface" style="width:${model.width}px;height:${model.height}px"><svg class="graph-edges" width="${model.width}" height="${model.height}" aria-label="${t('relations')}">${edges}</svg>${model.lanes.map((lane,i)=>`<div class="lane-label" style="left:${i*232+16}px"><small>${e(lane.identity_state)}</small><span class="mono">${e(lane.label_ref)}</span></div>`).join('')}${model.nodes.map(node=>{const p=model.positions.get(node.step_id);return `<button class="graph-node" style="left:${p.x}px;top:${p.y}px" data-action="turn-step" data-value="${e(node.step_id)}" data-source="${e(source)}"><strong>${e(node.kind)} · ${e(node.status)}</strong><small class="mono">${e(node.step_id.slice(0,22))}</small></button>`;}).join('')}</div></div>${!model.nodes.length?`<p>${t('graph_not_loaded')}</p>`:''}${graph.next?button(t('more'),'graph-more','','class="raised"'):''}<details><summary>${t('relations')} (${model.edges.length})</summary>${model.edges.map(edge=>`<p class="relation-evidence"><strong>${e(edge.type)} · ${e(edge.state)}</strong><small class="mono">${e(edge.from_ref.id)} → ${e(edge.to_ref.id)}</small><span>${e(edge.confidence)}</span><pre>${e(JSON.stringify(edge.evidence||[],null,2))}</pre></p>`).join('')}</details></section>`;
}
