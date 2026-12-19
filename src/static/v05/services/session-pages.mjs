// feature_ids: SEQ-03, APP-02
export function appendSessionPage(previous,page){
  if(page.snapshot_id!==previous.snapshot_id||page.as_of!==previous.as_of||page.data.session.session_id!==previous.data.session.session_id||page.data.session.source_id!==previous.data.session.source_id)throw new Error('Snapshot changed');
  return {...page,fromDirectory:previous.fromDirectory,data:{...page.data,turns:[...previous.data.turns,...page.data.turns],
    unresolved_step_ids:[...(previous.data.unresolved_step_ids||[]),...(page.data.unresolved_step_ids||[])]}};
}

export function sessionSnapshot({scope,sessions,list},id,source){
  // An unbounded session lookup can cover older days than the recent list.
  if(!scope.since||!scope.until||scope.session||scope.client_session_id)return null;
  const page=[...sessions.pages,...list.pages].find(p=>p.data.items.some(row=>row.session_id===id&&row.source_id===source));
  return page?.snapshot_id??null;
}

// Only follow explicit outgoing session links in the same frozen directory.
// Keep each cursor attached to its session and leave long graphs pageable.
export async function readGraphBatch({root,snapshotId,graph,includeChildren,excludeSession,read}){
  const pages=[...graph.pages], pending=graph.next?[...graph.next]:[{id:root}];
  const seen=new Set([...pages.map(p=>p.graphSession),...pending.map(p=>p.id),excludeSession]);
  for(let count=0;pending.length&&count<4;count++){
    if(count&&pending[0].link)break;
    const {id,link}=pending.shift();
    let page;
    try{page=await read(id,link);}
    catch(error){
      // A related session can be outside the current date or kind filters.
      if(id!==root&&!link&&error.code==='not_found')continue;
      throw error;
    }
    if(page.snapshot_id!==snapshotId||(pages.length&&page.as_of!==pages[0].as_of))throw new Error('Snapshot changed');
    pages.push({...page,graphSession:id});
    if(includeChildren&&!graph.turnId){
      for(const edge of page.data.edges){
        if(edge.type!=='parent_session'||edge.state!=='accepted'||edge.from_ref.type!=='session'||edge.from_ref.id!==id||edge.to_ref.type!=='session')continue;
        const child=edge.to_ref.id;
        if(!child||seen.has(child))continue;
        seen.add(child);
        pending.push({id:child});
      }
    }
    if(page.next.page)pending.push({id,link:page.next.page});
  }
  return {pages,next:pending.length?pending:null};
}
