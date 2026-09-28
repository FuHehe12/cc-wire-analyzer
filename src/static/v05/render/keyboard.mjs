// feature_ids: APP-02, PRO-05, SEQ-05
export function workspaceKey(event,{state,root,history,action,review,t}) {
  if(event.isComposing||state.review||state.modelReview)return false;
  if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='k'){
    event.preventDefault();(root.querySelector('input[type=search]')||root.querySelector('#since'))?.focus();return true;
  }
  if((event.ctrlKey||event.metaKey)&&event.key==='Enter'){const form=event.target.closest('form');if(form){event.preventDefault();form.requestSubmit();return true;}}
  if(event.altKey&&['ArrowLeft','ArrowRight'].includes(event.key)){event.preventDefault();history?.[event.key==='ArrowLeft'?'back':'forward']();return true;}
  if(event.key==='Escape'&&state.locateOrigin&&!state.full){event.preventDefault();action('locate-return');return true;}
  if(event.key==='?'&&!event.target.closest('input,textarea,select,[contenteditable=true]')){event.preventDefault();review(t('keyboard_help'));return true;}
  return false;
}
