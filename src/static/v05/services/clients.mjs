import {errorSnapshot} from './errors.mjs';
// feature_ids: CON-01, TOOL-06, APP-02, NFR-07
import {createReadChannel} from './query.mjs';
import {freezeJson,stableJson} from '../core/json.mjs';
import {clientDraft,clientProfile} from '../core/client-input.mjs';
export function createClientsController({api,contracts,write,getSettings,onSettings,getRuntime,readRuntime,refreshLines=()=>{},native=()=>globalThis.pywebview?.api,onChange=()=>{},onError=()=>{},now=()=>Date.now()}){
  let state=freezeJson({status:'idle',items:[],profiles:[],launches:[],interrupted:[],directories:[],draft:null,dirty:false,health:null,history:null,review:null,busy:false,error:null,result:null}),disposed=false;
  const channels={list:createReadChannel(),interrupted:createReadChannel(),health:createReadChannel(),history:createReadChannel()};
  const publish=patch=>{if(!disposed){state=freezeJson({...state,...patch});onChange(state);}};
  const fail=error=>{publish({error:errorSnapshot(error),busy:false});onError(error);};
  const saved=()=>getSettings()?.client_profiles||[];
  async function loadInterrupted(){
    if(!getSettings()||!contracts.has('ui.clients.interrupted')){
      channels.interrupted.cancel();publish({interrupted:[]});return;
    }
    const ticket=channels.interrupted.begin('interrupted');
    await channels.interrupted.settle(ticket,signal=>api.read('ui.clients.interrupted',{signal}),
      page=>publish({interrupted:page.data.items||[]}),error=>{publish({interrupted:[]});fail(error);});
  }
  async function load(){
    const ticket=channels.list.begin('clients');publish({status:'loading',error:null});
    await channels.list.settle(ticket,signal=>api.read('clients.list',{signal}),page=>{
      const observed=state.result?.kind==='launch'?page.data.launches.find(item=>item.launch_id===state.result.data.launch_id):null;
      publish({status:'ready',...page.data,...(observed?{result:{kind:'launch',data:observed}}:{})});
    },error=>{publish({status:'error'});fail(error);});
    if(!channels.list.matches(ticket))return;
    await loadInterrupted();
    if(channels.list.matches(ticket)&&contracts.has('ui.directories.list')&&getSettings()){
      await channels.list.settle(ticket,signal=>api.read('ui.directories.list',{signal}),
        page=>publish({directories:page.data.items}),fail);
    }
  }
  function edit(profile){const client=profile?.client||state.items.find(item=>item.installed)?.client||'claude',detected=state.items.find(item=>item.client===client);publish({draft:clientDraft(profile,{client,executable_id:detected?.executable_id||'',cwd_token:state.directories[0]?.cwd_token||''}),dirty:false,review:null,result:null});}
  return Object.freeze({snapshot:()=>state,load,loadInterrupted,
    reviewCleanup(id){
      const item=state.interrupted.find(row=>row.plan_id===id);
      if(!state.busy&&item&&!item.blocked&&getSettings()&&contracts.has('ui.clients.cleanup'))
        publish({review:{kind:'cleanup',item},error:null,result:null});
    },
    async cleanup(){
      const review=state.review;
      if(state.busy||review?.kind!=='cleanup'||!getSettings()||!contracts.has('ui.clients.cleanup'))return;
      const item=review.item,current=state.interrupted.find(row=>row.plan_id===item.plan_id);
      if(!current||current.blocked||current.revision!==item.revision){
        publish({review:null,error:{code:'config_changed'}});return;
      }
      publish({busy:true,error:null});
      try{
        const page=await write('ui.clients.cleanup',{plan_id:item.plan_id,expected_revision:item.revision,confirmed_exited:true});
        if(page){
          publish({review:null,result:{kind:'cleanup',data:page.data},interrupted:state.interrupted.filter(row=>row.plan_id!==item.plan_id)});
          await loadInterrupted();
        }
      }catch(error){
        publish({review:null});await loadInterrupted();fail(error);
      }finally{publish({busy:false});}
    },
    edit(id=null){const profile=id?saved().find(item=>item.profile_id===id):null;if(id&&!profile)return;if(state.dirty){publish({review:{kind:'discard',next:id}});return;}edit(profile);},
    change(field,value){if(!state.draft)return;const draft={...state.draft,[field]:value};if(field==='client'){draft.executable_id=state.items.find(item=>item.client===value)?.executable_id||'';draft.client_profile=null;draft.continue=false;draft.resume='';draft.upstreams_text='';}publish({draft,dirty:true});},
    discard(){if(state.dirty)publish({review:{kind:'discard',next:false}});else publish({draft:null});},
    confirmDiscard(){const id=state.review?.next;if(state.review?.kind!=='discard')return;if(id===false)publish({draft:null,dirty:false,review:null});else edit(id?saved().find(item=>item.profile_id===id):null);},
    dismiss(){if(!state.busy)publish({review:null});},
    async chooseDirectory(){const choose=native()?.choose_directory;if(typeof choose!=='function')throw Object.assign(new Error('Use the native desktop directory picker'),{code:'desktop_required'});const original=state.draft?.profile_id;const chosen=await choose();if(!chosen)return;if(typeof chosen.cwd_token!=='string'||typeof chosen.label!=='string')throw new TypeError('Invalid native directory registration');publish({directories:[...state.directories.filter(item=>item.cwd_token!==chosen.cwd_token),chosen]});if(state.draft?.profile_id===original&&original)publish({draft:{...state.draft,cwd_token:chosen.cwd_token},dirty:true});},
    async save(){if(state.busy||!state.draft)return;const before=state.draft,key=stableJson(before),settings=getSettings();if(!settings)return;const profile=clientProfile(before);publish({busy:true,error:null});try{const page=await write('ui.config.save',{expected_revision:settings.revision,changes:{client_profiles:[...saved().filter(item=>item.profile_id!==profile.profile_id),profile]}});if(page){onSettings(page.data);if(stableJson(state.draft)===key)publish({draft:clientDraft(page.data.client_profiles.find(item=>item.profile_id===profile.profile_id)),dirty:false});await load();}}catch(error){fail(error);}finally{publish({busy:false});}},
    requestRemove(id){const profile=saved().find(item=>item.profile_id===id);if(profile)publish({review:{kind:'remove',id,client:profile.client,revision:getSettings().revision}});},
    async remove(){const review=state.review;if(state.busy||review?.kind!=='remove')return;publish({busy:true});try{const page=await write('ui.config.save',{expected_revision:review.revision,changes:{client_profiles:saved().filter(item=>item.profile_id!==review.id)}});if(page){onSettings(page.data);publish({review:null,...(state.draft?.profile_id===review.id?{draft:null,dirty:false}:{})});await load();}}catch(error){fail(error);}finally{publish({busy:false});}},
    async health(client){const ticket=channels.health.begin(client);channels.history.cancel();publish({health:{client,status:'loading',data:null},history:null,result:null});await channels.health.settle(ticket,signal=>api.read('clients.health',{path:{name:client},signal}),page=>publish({health:{client,status:'ready',data:page.data}}),error=>{publish({health:{client,status:'error',data:null}});fail(error);});},
    async history(client){const ticket=channels.history.begin(client);publish({history:{client,status:'loading',items:[]}});await channels.history.settle(ticket,signal=>api.read('clients.history',{path:{name:client},signal}),page=>publish({history:{client,status:'ready',items:page.data.items}}),error=>{publish({history:{client,status:'error',items:[]}});fail(error);});},
    async prepare(id){if(state.busy||state.dirty)return;publish({busy:true,review:null,error:null,result:null});try{const page=await write('ui.clients.prepare',{profile_id:id});if(page){const runtime=await readRuntime();publish({review:{kind:'start',plan:page.data,revision:runtime.runtime_revision}});}}catch(error){fail(error);}finally{publish({busy:false});}},
    async start(){const review=state.review;if(state.busy||review?.kind!=='start')return;if(review.plan.expires_at*1000<=now())throw Object.assign(new Error('Refresh the expired launch plan'),{code:'preview_expired'});publish({busy:true,error:null});try{const page=await write('ui.clients.start',{plan_id:review.plan.plan_id,expected_runtime_revision:review.revision});if(page){publish({review:null,result:{kind:'launch',data:page.data}});await Promise.all([load(),readRuntime(),refreshLines()]);}}catch(error){if(error.code==='outcome_unknown'){publish({review:null});await Promise.allSettled([load(),readRuntime(),refreshLines()]);}fail(error);}finally{publish({busy:false});}},
    reviewRestore(id){const item=state.history?.items.find(row=>row.history_id===id),health=state.health?.data;if(item&&health?.observed_config_revision&&health.client===state.history.client)publish({review:{kind:'restore',client:health.client,item,revision:health.observed_config_revision}});},
    async restore(){const review=state.review;if(state.busy||review?.kind!=='restore')return;if(getRuntime()?.recording_sessions?.length)throw Object.assign(new Error('Stop all recordings before restoring configuration'),{code:'recording_active'});publish({busy:true,error:null});try{const page=await write('clients.restore',{history_id:review.item.history_id,expected_revision:review.revision},{name:review.client});if(page){publish({review:null,result:{kind:'restore',data:page.data}});await this.health(review.client);publish({result:{kind:'restore',data:page.data}});}}catch(error){fail(error);}finally{publish({busy:false});}},
    dispose(){disposed=true;Object.values(channels).forEach(channel=>channel.dispose());},
  });
}
