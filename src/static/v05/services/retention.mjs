// feature_ids: APP-02, REC-06, NFR-07
import {freezeJson,stableJson} from '../core/json.mjs';
export const retentionShortens=(before,after)=>after>0&&(before===0||after<before);
export function createRetentionController({api,contracts,write,onSettings,onChange=()=>{},onError=()=>{},now=()=>Date.now()}){
  let state=freezeJson({baseline:null,draft:null,dirty:false,busy:false,preview:null,error:null,saved:false}),disposed=false,editEpoch=0;
  const fields=['retention_days','cache_days'];
  const publish=(patch,kind)=>{
    if(disposed)return;
    const next={...state,...patch};
    next.dirty=Boolean(next.draft&&fields.some(key=>next.draft[key]!==next.baseline?.[key]));
    state=freezeJson(next);onChange(state,kind);
  };
  const fail=error=>{publish({error:{code:error.code||'connection_unavailable',reason:error.reason||error.message},...(error.code==='outcome_unknown'?{}:{preview:null})});onError(error);};
  function check(){if(!state.draft||!state.baseline)throw Error('Retention settings are not loaded');for(const value of Object.values(state.draft))if(!Number.isInteger(value)||value<0||value>36500)throw Object.assign(Error('Retention days must be 0–36500'),{code:'bad_parameter'});}
  async function save(preview=null){const draft=state.draft,stamp=stableJson(draft),revision=state.baseline.revision;if(preview&&(preview.expires_at<=now()*1000||preview.retention_days!==draft.retention_days||preview.settings_revision!==revision)){const error=Object.assign(Error('Prepare a new retention preview'),{code:'preview_expired'});fail(error);throw error;}publish({busy:true,error:null});try{const page=await write('ui.config.save',{expected_revision:revision,changes:{retention:draft},...(preview?{retention_preview_token:preview.preview_token}:{})});if(page){onSettings(page.data);publish({baseline:{revision:page.data.revision,...page.data.retention},preview:null,saved:true,...(stableJson(state.draft)===stamp?{draft:page.data.retention}:{})});}}catch(error){fail(error);}finally{publish({busy:false});}}
  return Object.freeze({snapshot:()=>state,
    sync(settings){if(settings&&!state.dirty&&!state.busy)publish({baseline:{revision:settings.revision,...settings.retention},draft:settings.retention,preview:null});},
    edit(key,value){if(!fields.includes(key))throw TypeError('Unknown retention field');editEpoch++;publish({draft:{...state.draft,[key]:value},preview:null,saved:false},'edit');},
    dismiss(){if(!state.busy)publish({preview:null});},
    async reload(){if(state.busy)return;const page=await api.read('ui.config.get');onSettings(page.data);publish({baseline:{revision:page.data.revision,...page.data.retention},draft:state.draft||page.data.retention,preview:null,error:null});},
    async prepare(){if(state.busy)return;check();if(!retentionShortens(state.baseline.retention_days,state.draft.retention_days))return save();if(!contracts.has('ui.retention.preview'))throw Object.assign(Error('Retention preview is not registered'),{code:'capability_unavailable'});const epoch=editEpoch,draft=state.draft;publish({busy:true,error:null,preview:null});try{const page=await write('ui.retention.preview',{expected_revision:state.baseline.revision,retention_days:draft.retention_days});if(page&&epoch===editEpoch){if(page.data.settings_revision!==state.baseline.revision||page.data.retention_days!==draft.retention_days)throw Error('Retention preview changed its settings');publish({preview:page.data});}}catch(error){fail(error);}finally{publish({busy:false});}},
    confirm(){if(state.busy||!state.preview)return;check();return save(state.preview);},
    dispose(){disposed=true;editEpoch++;},
  });
}
