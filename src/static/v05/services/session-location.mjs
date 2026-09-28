// feature_ids: SEQ-03, SEQ-05, PRO-05
export async function locateStep(step,{current,openSession,loadGraph}) {
  const same=()=>current().view==='sessions'&&current().conversation?.data.session.session_id===step.session_id;
  await openSession(step.session_id,step.source_id);
  while(same()&&step.turn_id&&!current().conversation.data.turns.some(turn=>turn.turn_id===step.turn_id)&&current().conversation.next.page) {
    const before=current().conversation.data.turns.length;
    await openSession(step.session_id,step.source_id,true);
    if(!same()||current().conversationStatus!=='ready'||current().conversation.data.turns.length<=before)return {state:'interrupted'};
  }
  if(!same()||current().conversationStatus!=='ready')return {state:'interrupted'};
  if(!current().conversation.data.turns.some(turn=>turn.turn_id===step.turn_id))return {state:'turn_unknown'};
  current().openTurns=[step.turn_id];
  await loadGraph(step.turn_id);
  const sameGraph=()=>same()&&current().graph?.turnId===step.turn_id&&current().graph.status==='ready';
  while(sameGraph()&&current().graph.next&&!current().graph.pages.some(page=>page.data.nodes.some(node=>node.step_id===step.step_id))) {
    const before=current().graph.pages.length;
    await loadGraph(step.turn_id,true);
    if(!sameGraph()||current().graph.pages.length<=before)return {state:'interrupted'};
  }
  if(!sameGraph())return {state:'interrupted'};
  const index=current().graph.pages.flatMap(page=>page.data.nodes).filter(node=>node.turn_id===step.turn_id).findIndex(node=>node.step_id===step.step_id);
  if(index>=0)current().graph.windowStart=Math.max(0,index-10);
  return {state:index>=0?'located':'step_unknown'};
}
