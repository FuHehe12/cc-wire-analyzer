// feature_ids: SEQ-05, APP-02
export function shouldFollow(state,{selection='',now=Date.now()}={}) {
  const counts=state.discovery?.counts;
  return Boolean(state.followNew&&state.view==='requests'&&!state.full&&!state.review&&!state.modelReview&&!state.copying&&!selection&&!state.tableScroll&&
    state.scope.source==='local'&&(!state.scope.since||Date.parse(state.scope.since)<=now)&&(!state.scope.until||Date.parse(state.scope.until)>now)&&
    !['loading','preparing'].includes(state.list.status)&&counts?.status==='ready'&&counts.new_count>0);
}
