// feature_ids: TOOL-03, APP-02
import {createReadChannel} from './query.mjs';
import {freezeJson} from '../core/json.mjs';
import {ContractError} from './schema.mjs';
export function createAnnotationsController({api,write,onChange=()=>{},onError=()=>{}}){
  const channel=createReadChannel();let state=freezeJson({id:null,saved:null,note:'',dirty:false,busy:false,visible:false,status:'idle',error:null}),disposed=false;
  const publish=patch=>{if(!disposed){state=freezeJson({...state,...patch});onChange(state);}};
  const fail=error=>{publish({error:{code:error.code||'connection_unavailable',reason:error.reason||error.message}});onError(error);};
  return Object.freeze({snapshot:()=>state,
    async open(id){if(state.id===id&&state.saved){publish({visible:true});return;}const ticket=channel.begin(id);publish({id,saved:null,note:'',dirty:false,visible:true,status:'loading',error:null});await channel.settle(ticket,signal=>api.read('ui.annotation.get',{path:{id},signal}),page=>{if(page.data.target_step_id!==id)throw new ContractError('Annotation belongs to another step');publish({saved:page.data,note:page.data.note,status:'ready'});},error=>{publish({status:'error'});fail(error);});},
    edit(note){publish({note,dirty:note!==state.saved?.note});},
    async save(){if(state.busy||!state.saved)return;const id=state.id,note=state.note,revision=state.saved.revision;publish({busy:true,error:null});try{const page=await write('ui.annotation.save',{expected_revision:revision,note},{id});if(page&&state.id===id){if(page.data.target_step_id!==id)throw new ContractError('Annotation save returned another step');publish({saved:page.data,dirty:state.note!==note});}}catch(error){fail(error);}finally{publish({busy:false});}},
    hide(){publish({visible:false});},clear(){channel.cancel();publish({id:null,saved:null,note:'',dirty:false,visible:false,status:'idle',error:null});},
    dispose(){disposed=true;channel.dispose();},
  });
}
