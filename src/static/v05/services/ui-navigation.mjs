// feature_ids: APP-02, SEQ-05, PRO-05, NFR-07
import {byteLength} from '../core/json.mjs';
import {serializeRoute,workspacePaths} from '../core/router.mjs';
const fields=['view','full','selected','scope','filters','list','sessions','conversation','conversationTarget','conversationStatus','graph','openTurns','readers','partSearch','sessionSearch','sessionQuery','analysisDrafts','comparison','locateOrigin'];
export function navigationAction(target){return Boolean(target.dataset.step||target.dataset.session||['view','full','back','part','turn-step','locate-conversation','locate-return','adjacent-step'].includes(target.dataset.action));}
export function createUiNavigation({state,root,host=globalThis,render,onError,timezone,cancelReads}) {
  const entries=new Map();let current=0,sequence=0,ready=false,restoring=false,epoch=0;
  const capture=()=>({fields:Object.fromEntries(fields.filter(key=>state[key]!==undefined).map(key=>[key,structuredClone(state[key])])),scroll:Object.fromEntries([...root.querySelectorAll('[data-scroll]')].map(node=>[node.dataset.scroll,{top:node.scrollTop,left:node.scrollLeft}])),focus:root.ownerDocument.activeElement?.id||null});
  const put=(key,value)=>{entries.set(key,value);const sizes=new Map([...entries].map(([id,snapshot])=>[id,byteLength(snapshot)]));let size=[...sizes.values()].reduce((sum,n)=>sum+n,0);for(const [id,bytes] of sizes){if(entries.size<=30&&size<=16*1024*1024)break;if(id!==current){entries.delete(id);size-=bytes;}}};
  const hash=()=>{
    const path=workspacePaths[state.view]||'/recording/requests';
    const scoped=path.startsWith('/recording/')||['errors','unknowns'].includes(state.view),params=scoped?{source:state.scope.source,...(state.scope.since?{since:state.scope.since,until:state.scope.until}:{})}:{};
    if(state.full&&state.selected){params.source=state.selected.source_id;params.step=state.selected.id;return serializeRoute({path:'/recording/requests',params},{timezone});}
    if(path==='/recording/sessions'&&state.conversation)params.session=state.conversation.data.session.session_id;
    return serializeRoute({path,params},{timezone});
  };
  const update=()=>{state.historyInfo={back:[...entries.keys()].some(id=>id<current),forward:[...entries.keys()].some(id=>id>current)};render();};
  async function restore(snapshot){
    const ticket=++epoch;restoring=true;cancelReads();Object.assign(state,snapshot.fields);render();
    try{for(const pane of ['preview','request','response']){const saved=snapshot.fields.readers[pane];if(!saved?.ref)continue;const reader=state.controllers[pane];if(!reader.restore(saved)){await reader.open(saved.ref,{direction:pane==='preview'?null:pane});if(ticket!==epoch)return;if(saved.part)await reader.select(saved.part.part_id,saved.part.field);}}
      if(ticket!==epoch)return;render();for(const node of root.querySelectorAll('[data-scroll]')){const scroll=snapshot.scroll[node.dataset.scroll];if(scroll){node.scrollTop=scroll.top;node.scrollLeft=scroll.left;}}if(snapshot.focus)root.ownerDocument.getElementById(snapshot.focus)?.focus({preventScroll:true});
    }finally{if(ticket===epoch){restoring=false;update();}}
  }
  const pop=event=>{if(!ready)return;const key=event.state?.ccwa;if(!Number.isSafeInteger(key)||!entries.has(key)){onError(Object.assign(new Error('This navigation snapshot expired; reload the addressed query'),{code:'snapshot_expired'}));return;}put(current,capture());current=key;restore(entries.get(key)).catch(onError);};
  host.addEventListener('popstate',pop);
  return {
    ready(){ready=true;put(current,capture());host.history.replaceState({ccwa:current},'',hash());update();},
    async perform(run){if(!ready||restoring)return run();put(current,capture());const previous=current;for(const id of entries.keys())if(id>current)entries.delete(id);current=++sequence;host.history.pushState({ccwa:current},'',host.location.hash);const key=current;
      try{return await run();}finally{if(current===key&&!restoring){put(key,capture());host.history.replaceState({ccwa:key},'',hash());update();}else if(!entries.has(previous))entries.delete(key);}},
    back(){host.history.back();},forward(){host.history.forward();},
    dispose(){epoch++;ready=false;entries.clear();host.removeEventListener('popstate',pop);},
  };
}
