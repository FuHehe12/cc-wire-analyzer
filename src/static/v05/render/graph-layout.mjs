// feature_ids: SEQ-03, APP-02
// Reflow the bounded local graph using measured typography, including UI zoom.
export function edgePath(a, b, {gap = 20, columnGap = 36, sameLaneDirect = true} = {}) {
  const ax = a.x + a.width / 2, ay = a.y + a.height;
  const bx = b.x + b.width / 2, by = b.y;
  if (Math.abs(a.x - b.x) < 1) {
    if (sameLaneDirect) return `M${ax},${ay} L${bx},${by}`;
    const rightA = a.x + a.width, rightB = b.x + b.width;
    const midA = a.y + a.height / 2, midB = b.y + b.height / 2;
    const bulge = Math.max(22, columnGap * 0.72);
    return `M${rightA},${midA} C${rightA + bulge},${midA} ${rightB + bulge},${midB} ${rightB},${midB}`;
  }
  const goRight = bx > ax;
  const startX = goRight ? a.x + a.width : a.x;
  const startY = a.y + a.height * 0.55;
  const endX = goRight ? b.x : b.x + b.width;
  const endY = b.y + Math.min(24, b.height * 0.45);
  const dx = Math.max(36, Math.abs(endX - startX) * 0.48);
  return `M${startX},${startY} C${startX + (goRight ? dx : -dx)},${startY} ${endX + (goRight ? -dx : dx)},${endY} ${endX},${endY}`;
}

export function layoutGraphs(root, style = getComputedStyle) {
  for (const surface of root.querySelectorAll('.graph-surface')) {
    const nodes = [...surface.querySelectorAll('[data-graph-step]')];
    const lanes = [...surface.querySelectorAll('[data-graph-lane]')];
    const cols = [...surface.querySelectorAll('[data-graph-column]')];
    if (!nodes.length) continue;
    const sheet = style(surface);
    const gap = parseFloat(sheet.rowGap) || 20;
    const columnGap = parseFloat(sheet.columnGap) || 36;
    const pad = 16;
    const width = Math.max(220, ...nodes.map(node => node.offsetWidth));
    const laneIndex = new Map(lanes.map((lane, index) => [lane.dataset.graphLane, index]));
    const colWidth = width + columnGap;
    for (const lane of lanes) {
      const idx = laneIndex.get(lane.dataset.graphLane) || 0;
      lane.style.left = `${idx * colWidth + pad}px`;
      lane.style.width = `${width}px`;
    }
    let top = Math.max(48, ...lanes.map(lane => lane.offsetTop + lane.offsetHeight)) + gap;
    const positions = new Map();
    const laneOrder = new Map();
    for (const node of nodes) {
      const laneId = node.dataset.lane;
      const idx = laneIndex.get(laneId) || 0;
      const x = idx * colWidth + pad;
      const height = node.offsetHeight;
      node.style.left = `${x}px`;
      node.style.top = `${top}px`;
      const seq = laneOrder.get(laneId) || [];
      positions.set(node.dataset.graphStep, {x, y: top, width: node.offsetWidth, height, laneId, lanePos: seq.length});
      seq.push(node.dataset.graphStep);
      laneOrder.set(laneId, seq);
      top += height + gap;
    }
    const totalWidth = Math.max(width + pad * 2, lanes.length * colWidth - columnGap + pad * 2);
    const totalHeight = top + pad;
    surface.style.width = `${totalWidth}px`;
    surface.style.height = `${totalHeight}px`;
    for (const col of cols) {
      const idx = laneIndex.get(col.dataset.graphColumn) || 0;
      col.style.left = `${idx * colWidth + pad - columnGap / 2 + 4}px`;
      col.style.width = `${width + columnGap - 8}px`;
      col.style.height = `${totalHeight}px`;
    }
    const svg = surface.querySelector('svg');
    if (!svg) continue;
    svg.setAttribute('width', String(totalWidth));
    svg.setAttribute('height', String(totalHeight));
    for (const edge of svg.querySelectorAll('[data-from]')) {
      const a = positions.get(edge.dataset.from), b = positions.get(edge.dataset.to);
      if (!a || !b) continue;
      const sameLaneDirect = a.laneId === b.laneId && b.lanePos === a.lanePos + 1;
      edge.setAttribute('d', edgePath(a, b, {gap, columnGap, sameLaneDirect}));
    }
  }
}
