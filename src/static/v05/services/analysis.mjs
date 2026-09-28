// feature_ids: TOOL-01, TOOL-03, TOOL-04, TOOL-05, TOOL-07, NFR-11
import {createReadChannel,continuation,textContinuation} from './query.mjs';
import {freezeJson,byteLength,stableJson} from '../core/json.mjs';
import {ContractError} from './schema.mjs';

export const analysisOperations=Object.freeze({search:'search.list',stats:'stats.get',errors:'errors.list',unknowns:'unknowns.list',tools:'tools.list',compare:'compare.get',timing:'steps.list',changes:'steps.list',instructions:'instructions.list'});
const empty=()=>({status:'idle',pages:[],next:null,snapshotId:null,asOf:null,scope:null,error:null,job:null});
// Every branch has its own cancellation generation but remains bound to one
// service snapshot. Deferred responses are not counted as empty result pages.
export function createAnalysisController({api,contracts,operation,origin,watchJob,onChange=()=>{},onError=()=>{},checkBudget=()=>{},maxBytes=4*1024*1024}) {
  const channel=createReadChannel();let state=freezeJson(empty()),initial=null,expectedPath={},disposed=false;
  const publish=patch=>{if(disposed)return;const next=freezeJson({...state,...patch});if(byteLength(next)>maxBytes)throw Object.assign(new Error('Analysis page budget reached'),{code:'cache_budget'});checkBudget(next);state=next;onChange(state);};
  const fail=error=>{publish({status:'error',error:{code:error.code||'connection_unavailable',reason:error.reason||error.message||null,requestId:error.envelope?.request_id||error.requestId||null}});onError(error);};
  async function read(options,{append=false,expectedSnapshot=null}={}) {
    const ticket=channel.begin(stableJson({operation,options}));publish({status:'loading',error:null});
    await channel.settle(ticket,signal=>api.read(operation,{...options,signal}),page=>{
      if(stableJson(options.path||{})!==stableJson(expectedPath))throw new ContractError('Analysis continuation changed object path');
      const snapshot=state.snapshotId||expectedSnapshot;
      if(snapshot&&page.snapshot_id!==snapshot||state.asOf&&page.as_of!==state.asOf)throw new ContractError('Analysis continuation changed its frozen snapshot');
      if(page.data.job){
        if(!page.next.page)throw new ContractError('Deferred analysis has no continuation');
        publish({status:'preparing',job:page.data.job,snapshotId:page.snapshot_id,asOf:page.as_of});
        watchJob(page.data.job,()=>{if(channel.matches(ticket))return read(continuation(contracts,operation,page.next.page,origin),{append,expectedSnapshot:page.snapshot_id});},job=>{
          if(channel.matches(ticket))publish({status:job.state==='cancelled'?'cancelled':'error',error:{code:job.error?.code||job.code||'preparation_failed',reason:job.error?.message||null,requestId:null}});
        });return;
      }
      if(append&&state.pages.length&&(page.data.series||'main')!==(state.pages[0].data.series||'main'))throw new ContractError('Analysis continuation changed series');
      if(append&&operation==='steps.part'){const last=state.pages.at(-1).data;if(last.content_hash!==page.data.content_hash||last.total_chars!==page.data.total_chars||last.part_id!==page.data.part_id||last.field!==page.data.field||last.offset_chars+[...last.text].length!==page.data.offset_chars)throw new ContractError('Original excerpt changed or skipped characters');}
      if(append&&operation==='tools.result'){const last=state.pages.at(-1).data,now=page.data;if(last.tool_call_id!==now.tool_call_id||last.occurrence_id!==now.occurrence_id||last.content.kind!==now.content.kind||last.content.content_hash!==now.content.content_hash)throw new ContractError('Tool result identity changed');if(now.content.kind==='text'&&(last.content.total_chars!==now.content.total_chars||last.content.offset_chars+[...last.content.text].length!==now.content.offset_chars))throw new ContractError('Tool result changed or skipped characters');}
      if(operation==='snapshots.part'){const now=page.data,last=state.pages.at(-1)?.data,size=[...now.text].length;if(now.length_chars!==size||now.truncated!==Boolean(page.next.page)||now.offset_chars+size>now.total_chars||(now.truncated&&(!size||now.next_offset_chars!==now.offset_chars+size))||(append&&(!last||last.total_chars!==now.total_chars||last.offset_chars+[...last.text].length!==now.offset_chars)))throw new ContractError('Snapshot original range changed');}
      publish({status:page.coverage.complete?'ready':'partial',pages:append?[...state.pages,page]:[page],next:['steps.part','tools.result'].includes(operation)?textContinuation(page):page.next.page,snapshotId:page.snapshot_id,asOf:page.as_of,job:null});
    },fail);
  }
  return Object.freeze({snapshot:()=>state,
    async run({scope={},params={},path={},link=null,expectedSnapshot=null}={}) {
      if(!contracts.has(operation))throw new ContractError('Analysis operation is not registered');
      initial=freezeJson({scope,params,path,link,expectedSnapshot});channel.cancel();publish({...empty(),scope});
      const options=link?continuation(contracts,operation,link,origin):{path,params:{...scope,limit:50,max_bytes:262144,...params}};
      expectedPath=options.path||{};await read(options,{expectedSnapshot});
    },
    async more(){if(!state.next||['loading','preparing'].includes(state.status))return;await read(continuation(contracts,operation,state.next,origin),{append:true,expectedSnapshot:state.snapshotId});},
    retry(){return initial?this.run(initial):Promise.resolve();},
    cancel(){channel.cancel();publish({status:'cancelled'});},
    clear(){channel.cancel();initial=null;publish(empty());},
    dispose(){disposed=true;channel.dispose();},
  });
}
export const analysisItems=model=>(model?.pages||[]).flatMap(page=>page.data.items||[]);
