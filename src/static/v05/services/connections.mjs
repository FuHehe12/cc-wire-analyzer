// feature_ids: CON-02, CON-03, CON-04, CON-05, NFR-05
import {freezeJson,stableJson} from '../core/json.mjs';
import {createReadChannel} from './query.mjs';
export function createConnectionsController({api,contracts,write,getSettings,onSettings,getRuntime,readRuntime,review,onChange=()=>{},onError=()=>{}}) {
  const channel=createReadChannel();let disposed=false;
  let state=freezeJson({lines:[],status:'idle',upstream:'',mode:'manual',draft:null,dirty:false,busy:false,error:null});
  const publish=patch=>{if(!disposed){state=freezeJson({...state,...patch});onChange(state);}};
  const fail=error=>{publish({error:{code:error.code||'connection_unavailable',reason:error.reason||error.message}});onError(error);};
  function sync(){if(!state.dirty&&getSettings()?.recording)publish({draft:getSettings().recording});}
  return Object.freeze({snapshot:()=>state,sync,
    async load(){sync();if(!contracts.has('ui.lines.list')||!getSettings())return;const ticket=channel.begin('lines');publish({status:'loading'});await channel.settle(ticket,signal=>api.read('ui.lines.list',{signal}),page=>publish({lines:page.data.items,status:'ready'}),error=>{publish({status:'error'});fail(error);});},
    change(field,value){if(['mode','upstream'].includes(field))publish({[field]:value});else if(state.draft)publish({draft:{...state.draft,[field]:value},dirty:true});},
    async register(){if(state.busy)return;const upstream=state.upstream,mode=state.mode;publish({busy:true,error:null});try{const page=await write('ui.lines.save',{upstream_url:upstream,origin_kind:mode,...(mode==='takeover'?{client:'claude'}:{})});if(page){if(state.upstream===upstream)publish({upstream:''});await this.load();await readRuntime();}}catch(error){fail(error);}finally{publish({busy:false});}},
    async start(id){if(state.busy)return;const line=state.lines.find(item=>item.line_id===id);if(!line)return;const revision=getRuntime().runtime_revision;publish({busy:true,error:null});try{if(line.origin_kind==='takeover'&&!await review('takeover_confirm',line))return;const page=await write('recording.start',{mode:line.origin_kind==='takeover'?'takeover':'manual',line_ids:[id],expected_runtime_revision:revision});if(page)await Promise.all([this.load(),readRuntime()]);}catch(error){fail(error);}finally{publish({busy:false});}},
    async stopAll(revision){if(state.busy)return;publish({busy:true,error:null});try{const page=await write('recording.stop',{expected_runtime_revision:revision});if(page){await Promise.all([this.load(),readRuntime()]);return page;}}catch(error){fail(error);}finally{publish({busy:false});}},
    async release(id){if(state.busy)return;const line=state.lines.find(item=>item.line_id===id);if(!line)return;const revision=getRuntime().runtime_revision;publish({busy:true,error:null});try{if(!await review('release_confirm',line))return;const page=await write('ui.lines.release',{expected_runtime_revision:revision,confirm_client_detached:true},{id});if(page)await Promise.all([this.load(),readRuntime()]);}catch(error){fail(error);}finally{publish({busy:false});}},
    async save(){if(state.busy||!state.draft)return;const settings=getSettings(),draft=state.draft,key=stableJson(draft);if(draft.auto_start&&(!draft.line_ids.length||(draft.default_mode==='takeover'&&(draft.line_ids.length!==1||state.lines.find(line=>line.line_id===draft.line_ids[0])?.origin_kind!=='takeover'))))throw Object.assign(new Error('Select a compatible route for automatic recording'),{code:'bad_parameter'});publish({busy:true,error:null});try{const page=await write('ui.config.save',{expected_revision:settings.revision,changes:{recording:draft}});if(page){onSettings(page.data);if(stableJson(state.draft)===key)publish({draft:page.data.recording,dirty:false});}}catch(error){fail(error);}finally{publish({busy:false});}},
    discard(){publish({dirty:false});sync();},
    dispose(){disposed=true;channel.dispose();},
  });
}
