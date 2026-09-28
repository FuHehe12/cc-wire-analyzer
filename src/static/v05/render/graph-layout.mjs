// feature_ids: SEQ-03, APP-02
// Reflow the bounded local graph using measured typography, including UI zoom.
export function layoutGraphs(root, style = getComputedStyle) {
  for (const surface of root.querySelectorAll('.graph-surface')) {
    const nodes=[...surface.querySelectorAll('[data-graph-step]')],lanes=[...surface.querySelectorAll('[data-graph-lane]')];
    if (!nodes.length) continue;
    const sheet=style(surface),gap=parseFloat(sheet.rowGap)||0,columnGap=parseFloat(sheet.columnGap)||0;
    const width=Math.max(...nodes.map(node=>node.offsetWidth)),laneIndex=new Map(lanes.map((lane,index)=>[lane.dataset.graphLane,index]));
    let top=Math.max(...lanes.map(lane=>lane.offsetTop+lane.offsetHeight))+gap;
    const positions=new Map();
    for (const lane of lanes) lane.style.left=`${laneIndex.get(lane.dataset.graphLane)*(width+columnGap)+gap}px`;
    for (const node of nodes) {
      const x=laneIndex.get(node.dataset.lane)*(width+columnGap)+gap,height=node.offsetHeight;
      node.style.left=`${x}px`;node.style.top=`${top}px`;
      positions.set(node.dataset.graphStep,{x,y:top,width:node.offsetWidth,height});top+=height+gap;
    }
    surface.style.width=`${Math.max(width+gap*2,lanes.length*(width+columnGap)+gap)}px`;surface.style.height=`${top+gap}px`;
    const svg=surface.querySelector('svg');svg.setAttribute('width',surface.style.width);svg.setAttribute('height',surface.style.height);
    for (const edge of svg.querySelectorAll('[data-from]')) {
      const a=positions.get(edge.dataset.from),b=positions.get(edge.dataset.to);if(!a||!b)continue;
      const x=a.x+a.width/2,y=a.y+a.height,bx=b.x+b.width/2,by=b.y,side=a.width/2+columnGap/2;
      edge.setAttribute('d',a.x===b.x?`M${x},${y} C${x+side},${y} ${bx+side},${by} ${bx},${by}`:`M${x},${y} C${x},${y+gap} ${bx},${by-gap} ${bx},${by}`);
    }
  }
}
