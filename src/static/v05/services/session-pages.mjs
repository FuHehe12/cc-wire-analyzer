// feature_ids: SEQ-03, APP-02
export function appendSessionPage(previous,page){
  if(page.snapshot_id!==previous.snapshot_id||page.as_of!==previous.as_of||page.data.session.session_id!==previous.data.session.session_id||page.data.session.source_id!==previous.data.session.source_id)throw new Error('Snapshot changed');
  return {...page,data:{...page.data,turns:[...previous.data.turns,...page.data.turns],
    unresolved_step_ids:[...(previous.data.unresolved_step_ids||[]),...(page.data.unresolved_step_ids||[])]}};
}
