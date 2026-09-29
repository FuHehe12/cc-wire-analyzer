// feature_ids: APP-02, CON-05
export async function stopRecording(state,{review,t,render}){
  const revision=state.runtime?.runtime_revision;
  const owners=(state.runtime?.recording_sessions||[]).map(session=>`${session.control_session_id}: ${session.line_ids.length} ${t('lines')}`).join('\n');
  if(!state.authorized||!await review(`${t('stop_confirm')}\n\n${owners}`))return;
  const handled=state.errorObject,result=await state.connectionsController.stopAll(revision);
  if(result){if(handled?.operationId==='recording.stop'&&state.errorObject===handled){state.error=null;state.errorObject=null;state.recovery=null;}render();}
}
