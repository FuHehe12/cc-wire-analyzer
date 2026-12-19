// feature_ids: SEQ-02, SEQ-03, SEQ-05, NFR-08
import {businessLabel} from './discovery.mjs';
import {semanticLabel} from '../i18n/evidence.mjs';
import {edgePath} from '../render/graph-layout.mjs';
import {escapeText as e, button} from './html.mjs';

export function nodeLabel(node, t, state = {}) {
  const number = Number.isSafeInteger(node.ingest_seq) ? `#${node.ingest_seq}` : `…${node.step_id.slice(-12)}`;
  return {
    identity: `${t('requests')} ${number}`,
    preview: node.input_preview || node.preview || t('turn_input_missing'),
    status: `${businessLabel(state, 'request_kind', node.kind)} · ${businessLabel(state, 'status', node.status)}`,
  };
}

function nodeDuration(node) {
  const start = node.started_at?.epoch_us ?? node.started_at?.utc_us;
  const end = node.ended_at?.epoch_us ?? node.ended_at?.utc_us;
  if (typeof start === 'number' && typeof end === 'number' && end >= start) {
    const ms = (end - start) / 1000;
    return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
  }
  const iso = node.started_at?.iso || (typeof node.started_at === 'string' ? node.started_at : null);
  if (iso) {
    const d = new Date(iso);
    if (!Number.isNaN(d.getTime())) return d.toLocaleTimeString();
  }
  return '';
}

function nodeTone(node) {
  if (['upstream_error', 'network_error'].includes(node.status)) return 'node-error';
  if (node.kind === 'subagent') return 'node-subagent';
  if (node.kind === 'main') return 'node-main';
  if (['title', 'compact', 'count_tokens', 'quota_probe'].includes(node.kind)) return 'node-aux';
  return '';
}

function laneTitle(lane, index, nodes) {
  const hasSubagent = nodes.some(n => n.lane_id === lane.lane_id && n.kind === 'subagent');
  const raw = String(lane.label_ref || lane.lane_id || '');
  const short = raw.length > 26 ? `${raw.slice(0, 12)}…${raw.slice(-10)}` : raw;
  return {isSubagent: hasSubagent || index > 0, short, full: raw};
}

// Service graph relations remain evidence, never inferred by adjacency here.
export function graphModel(pages, turnId = null, windowStart = 0) {
  const unique = kind => [...new Map(pages.flatMap(page => page.data[kind]).map(item => [item[`${kind === 'lanes' ? 'lane' : kind === 'nodes' ? 'step' : 'relation'}_id`], item])).values()];
  const totals = new Map(pages.map(page => [page.graphSession, page.data.coverage.total_steps]));
  const all = unique('nodes');
  if (totals.size > 1) {
    all.sort((a, b) => (a.started_at?.utc_us ?? 0) - (b.started_at?.utc_us ?? 0)
      || (a.ingest_seq ?? 0) - (b.ingest_seq ?? 0) || a.step_id.localeCompare(b.step_id));
  }
  const candidates = all.filter(node => !turnId || node.turn_id === turnId);
  const start = Math.max(0, Math.min(Number.isSafeInteger(windowStart) ? windowStart : 0, Math.max(0, candidates.length - 1)));
  const nodes = candidates.slice(start, start + 80);
  const visible = new Set(nodes.map(node => node.step_id));
  const lanes = unique('lanes').filter(lane => nodes.some(node => node.lane_id === lane.lane_id));
  const sessions = new Set(lanes.map(lane => lane.session_id).filter(Boolean));
  const edges = unique('edges').filter(edge => visible.has(edge.from_ref.id) || visible.has(edge.to_ref.id)
    || (edge.type === 'parent_session' && sessions.has(edge.from_ref.id) && sessions.has(edge.to_ref.id)));
  const colWidth = 272, pad = 16;
  const laneOrder = new Map();
  const positions = new Map(nodes.map((node, index) => {
    const seq = laneOrder.get(node.lane_id) || [];
    const pos = {
      x: lanes.findIndex(lane => lane.lane_id === node.lane_id) * colWidth + pad,
      y: index * 102 + 66,
      width: 236,
      height: 78,
      laneId: node.lane_id,
      lanePos: seq.length,
    };
    seq.push(node.step_id);
    laneOrder.set(node.lane_id, seq);
    return [node.step_id, pos];
  }));
  return {
    nodes, candidates, start, end: start + nodes.length, lanes, edges, positions,
    width: Math.max(300, lanes.length * colWidth + pad),
    height: Math.max(240, nodes.length * 102 + 96),
    loaded: all.length,
    total: totals.size && [...totals.values()].every(Number.isSafeInteger)
      ? [...totals.values()].reduce((a, b) => a + b, 0) : null,
  };
}

export function renderTimeline(state, t) {
  const graph = state.graph;
  if (!graph) return '';
  const model = graphModel(graph.pages, graph.turnId, graph.windowStart);
  const source = state.conversation.data.session.source_id;
  const needle = (graph.search || '').trim().toLocaleLowerCase(state.language || 'zh');
  const matches = needle ? model.candidates.map((node, index) => ({node, index})).filter(({node}) => `${node.ingest_seq} ${node.step_id} ${node.input_preview || ''}`.toLocaleLowerCase(state.language || 'zh').includes(needle)) : [];
  const busy = ['loading', 'preparing'].includes(graph.status);
  const total = Array.isArray(graph.next) && graph.next.some(task => !task.link) ? null : model.total;
  const header = `<header class="graph-header"><div class="graph-header-title"><h3>${t(graph.turnId ? 'local_graph' : 'session_graph')}</h3>${graph.pages.length ? `<span class="chip">${t('graph_count')} ${model.nodes.length} · ${t('graph_loaded')} ${model.loaded} / ${total ?? '—'}</span>` : ''}</div><div class="graph-header-actions">${graph.turnId ? button(t('session_graph'), 'graph', '', 'class="subtle-btn"') : ''}${button(t('close_graph'), 'graph-close', '', 'class="raised"')}</div></header>`;
  const status = busy ? `<div class="reading-status" role="status">${t(graph.status === 'preparing' ? 'preparing' : 'loading')}${button(t('cancel'), 'graph-cancel', '', 'class="raised"')}</div>` : ['error', 'cancelled'].includes(graph.status) ? `<p role="status">${t(graph.status === 'error' ? 'failed' : 'read_cancelled')}</p>` : '';
  if (!graph.pages.length) return `<section class="local-graph" aria-busy="${busy}">${header}${status}</section>`;

  const defs = `<defs>
    <marker id="arrow-accepted" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1.5 L 9 5 L 0 8.5 z" class="arrow-head accepted"/></marker>
    <marker id="arrow-chronological" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M 0 1.5 L 9 5 L 0 8.5 z" class="arrow-head chronological"/></marker>
    <marker id="arrow-uncertain" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1.5 L 9 5 L 0 8.5 z" class="arrow-head uncertain"/></marker>
  </defs>`;

  const edges = model.edges.map(edge => {
    const a = model.positions.get(edge.from_ref.id), b = model.positions.get(edge.to_ref.id);
    if (!a || !b) return '';
    const sameLaneDirect = a.laneId === b.laneId && b.lanePos === a.lanePos + 1;
    const path = edgePath(a, b, {gap: 20, columnGap: 36, sameLaneDirect});
    const isChron = edge.type === 'chronological';
    const isUncertain = edge.state !== 'accepted';
    const isRelation = ['trigger', 'parent_executor', 'parent_session'].includes(edge.type);
    const marker = isUncertain ? 'url(#arrow-uncertain)' : isChron ? 'url(#arrow-chronological)' : 'url(#arrow-accepted)';
    const cls = `relation ${isChron ? 'chronological' : ''} ${isRelation ? 'dispatch' : ''} ${isUncertain ? 'uncertain' : ''}`;
    return `<path data-from="${e(edge.from_ref.id)}" data-to="${e(edge.to_ref.id)}" d="${path}" class="${cls}" marker-end="${marker}" tabindex="0"><title>${e(semanticLabel(edge.type, t))} · ${e(semanticLabel(edge.state, t))} · ${e(semanticLabel(edge.confidence, t))}\n${e(JSON.stringify(edge.evidence || []))}</title></path>`;
  }).join('');

  const columns = model.lanes.map((lane, i) => {
    const info = laneTitle(lane, i, model.nodes);
    return `<div data-graph-column="${e(lane.lane_id)}" class="lane-column ${info.isSubagent ? 'lane-subagent' : 'lane-main'}" style="left:${i * 272}px;width:264px;height:${model.height}px"></div>`;
  }).join('');

  const laneHeads = model.lanes.map((lane, i) => {
    const info = laneTitle(lane, i, model.nodes);
    return `<div data-graph-lane="${e(lane.lane_id)}" class="lane-label ${info.isSubagent ? 'is-subagent' : 'is-main'}" style="left:${i * 272 + 16}px" title="${e(info.full)}"><span class="lane-badge">${e(semanticLabel(lane.identity_state, t))}</span><span class="mono lane-ref">${e(info.short)}</span></div>`;
  }).join('');

  const nodeCards = model.nodes.map(node => {
    const p = model.positions.get(node.step_id), label = nodeLabel(node, t, state);
    const kindText = businessLabel(state, 'request_kind', node.kind);
    const statusText = businessLabel(state, 'status', node.status);
    const timing = nodeDuration(node);
    const isSelected = state.selected?.id === node.step_id;
    return `<button data-graph-step="${e(node.step_id)}" data-lane="${e(node.lane_id)}" class="graph-node ${nodeTone(node)} ${isSelected ? 'is-selected' : ''}" style="left:${p.x}px;top:${p.y}px" data-action="turn-step" data-value="${e(node.step_id)}" data-source="${e(source)}" title="${e(`${label.identity}\n${label.preview}\n${label.status}\n${node.step_id}`)}">
      <div class="node-head"><strong>${e(label.identity)}</strong><span class="node-kind">${e(kindText)}</span><span class="status ${e(node.status)}">${e(statusText)}</span></div>
      <span class="node-preview">${e(label.preview)}</span>
      ${timing ? `<small class="node-meta mono">${e(timing)}</small>` : ''}
    </button>`;
  }).join('');

  const toolbar = `<div class="graph-toolbar">
    <div class="graph-legend-bar" title="${e(t('graph_legend'))}">
      <span class="legend-item"><i class="legend-line accepted"></i>${e(t('relations'))}</span>
      <span class="legend-item"><i class="legend-line chronological"></i>${e(t('time'))}</span>
      <span class="legend-item"><i class="legend-line uncertain"></i>${e(t('turn_predecessor_unresolved'))}</span>
    </div>
    <div class="graph-controls">
      <input id="graph-search" type="search" placeholder="${e(t('graph_find'))}" aria-label="${e(t('graph_find'))}" value="${e(graph.search || '')}">
      ${model.candidates.length > 80 ? `<span class="muted mono">${model.start + 1}–${model.end}/${model.candidates.length}</span>${button(t('graph_previous'), 'graph-window', String(Math.max(0, model.start - 80)), `class="raised" ${model.start ? '' : 'disabled'}`)}${button(t('graph_next'), 'graph-window', String(model.start + 80), `class="raised" ${model.end < model.candidates.length ? '' : 'disabled'}`)}` : ''}
    </div>
  </div>`;

  return `<section class="local-graph" aria-busy="${busy}">${header}${status}${toolbar}
    ${needle ? `<div class="graph-matches"><small class="muted">${t('loaded')} ${Math.min(20, matches.length)} / ${matches.length} ${t('steps')}</small><div class="graph-match-list">${matches.slice(0, 20).map(({node, index}) => button(nodeLabel(node, t, state).identity + ' · ' + (node.input_preview || t('turn_input_missing')), 'graph-window', String(Math.max(0, index - 10)), 'class="step-link"')).join('') || `<span class="muted">${t('graph_match_empty')}</span>`}</div></div>` : ''}
    <div class="graph-canvas" data-scroll="graph" tabindex="0"><div class="graph-surface" style="width:${model.width}px;height:${model.height}px">${columns}<svg class="graph-edges" width="${model.width}" height="${model.height}" aria-label="${t('relations')}">${defs}${edges}</svg>${laneHeads}${nodeCards}</div></div>
    ${!model.nodes.length ? `<p class="muted">${t('graph_not_loaded')}</p>` : ''}${graph.next ? button(t('more'), 'graph-more', '', 'class="raised"') : ''}
    <details class="graph-evidence-list"><summary>${t('relations')} (${model.edges.length})</summary>${model.edges.map(edge => `<p class="relation-evidence"><strong>${e(semanticLabel(edge.type, t))} · ${e(semanticLabel(edge.state, t))}</strong><small class="mono">${e(edge.from_ref.id)} → ${e(edge.to_ref.id)}</small><span>${e(semanticLabel(edge.confidence, t))}</span><pre>${e(JSON.stringify(edge.evidence || [], null, 2))}</pre></p>`).join('')}</details>
  </section>`;
}
