// feature_ids: TOOL-02, TOOL-06, APP-02, NFR-08
import {createReadChannel,continuation} from './query.mjs';
import {freezeJson,byteLength} from '../core/json.mjs';
import {cacheKey} from './cache.mjs';
import {ContractError} from './schema.mjs';
import {readModelSource} from './model-source.mjs';
export function createModelResultsController({api,contracts,cache,origin,onChange=()=>{}}) {
  const outline=createReadChannel(),part=createReadChannel(),source=createReadChannel();let releases=[];
  let state=freezeJson({jobId:null,data:null,status:'idle',selected:null,textKeys:[],chars:0,total:null,nextOffset:null,error:null,source:null,sourceStatus:'idle',sourceError:null});
  const publish=patch=>{state=freezeJson({...state,...patch});onChange(state);};
  const clear=()=>{releases.forEach(release=>release());releases=[];};
  const fail=error=>publish({status:'error',error:{code:error.code||'connection_unavailable'}});
  async function read(options,append) {
    const ticket=part.begin(`${state.jobId}:${state.selected.part_no}`);publish({status:'reading',error:null});
    await part.settle(ticket,signal=>api.read('ui.model.result.part',{...options,signal}),page=>{
      const value=page.data,length=[...value.text].length,offset=append?state.chars:0,end=offset+length;
      if(value.sha256!==state.selected.output_hash||value.offset_chars!==offset||value.length_chars!==length||end>value.total_chars||
        (append&&value.total_chars!==state.total)||value.next_offset_chars!==(end<value.total_chars?end:null)||(end<value.total_chars&&length===0))throw new ContractError('Model output range changed');
      const key=cacheKey({operation:'ui.model.result.part',params:options,ref:{source_id:'model_results',id:state.jobId,type:'result'},versions:{sha256:value.sha256}});
      if(!cache.get(key)&&!cache.set(key,page,{kind:'text'}))throw new ContractError('Model output cache budget reached');releases.push(cache.pin(key));
      publish({status:'ready',textKeys:append?[...state.textKeys,key]:[key],chars:end,total:value.total_chars,nextOffset:value.next_offset_chars});
    },fail);
  }
  return Object.freeze({snapshot:()=>state,
    async open(jobId,{append=false}={}) {
      if(!append){part.cancel();source.cancel();clear();publish({jobId,data:null,selected:null,textKeys:[],chars:0,total:null,nextOffset:null,source:null,sourceStatus:'idle',sourceError:null});}
      const options=append?continuation(contracts,'ui.model.results',state.data.next,origin):{path:{id:jobId},params:{limit:100,max_bytes:262144}};
      if(options.path.id!==jobId)throw new ContractError('Model continuation changes job');
      const ticket=outline.begin(jobId);publish({status:'loading',error:null});
      await outline.settle(ticket,signal=>api.read('ui.model.results',{...options,signal}),page=>{
        const data=page.data;if(data.result.job_id!==jobId||Boolean(data.next)!==data.truncated||(append&&(data.snapshot_id!==state.data.snapshot_id||data.result.revision!==state.data.result.revision)))throw new ContractError('Model result snapshot changed');
        const merged=append?{...data,segments:[...state.data.segments,...data.segments]}:data;if(byteLength(merged)>4*1024*1024)throw new ContractError('Model result directory budget reached');publish({status:'ready',data:merged});
      },fail);
    },
    async select(number) {
      const selected=state.data?.segments.find(item=>item.part_no===number);if(!selected?.read_link||!selected.output_hash)throw new ContractError('This segment has no readable output');
      const options=continuation(contracts,'ui.model.result.part',selected.read_link,origin);
      if(options.path.id!==state.jobId||options.path.part!==String(number)||options.params.sha256!==selected.output_hash)throw new ContractError('Model segment link changes content');
      part.cancel();source.cancel();clear();publish({selected,textKeys:[],chars:0,total:null,nextOffset:null,source:null,sourceStatus:'loading',sourceError:null});
      const ticket=source.begin(`${state.jobId}:${number}`);
      await Promise.all([read(options,false),source.settle(ticket,signal=>readModelSource(api,contracts,origin,state.data.result,selected,signal),value=>publish({source:value,sourceStatus:'ready'}),error=>publish({sourceStatus:'error',sourceError:{code:error.code||'connection_unavailable',reason:error.reason||error.message}}))]);
    },
    async more(){if(state.nextOffset===null||state.status==='reading')return;await read({path:{id:state.jobId,part:String(state.selected.part_no)},params:{sha256:state.selected.output_hash,offset_chars:state.nextOffset,length_chars:65536}},true);},
    text(){return state.textKeys.map(key=>{const page=cache.get(key);if(!page)throw new ContractError('Model output expired');return page.data.text;}).join('');},
    cancel(){part.cancel();source.cancel();publish({status:'cancelled',sourceStatus:state.sourceStatus==='loading'?'cancelled':state.sourceStatus});},
    dispose(){outline.dispose();part.dispose();source.dispose();clear();},
  });
}
