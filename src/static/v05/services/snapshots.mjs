// feature_ids: TOOL-03, APP-02, NFR-08
import {createReadChannel,continuation,validateSnapshotText} from './query.mjs';
import {cacheKey} from './cache.mjs';
import {freezeJson} from '../core/json.mjs';
import {ContractError} from './schema.mjs';
export function createSnapshotsController({api,contracts,cache,origin,onChange=()=>{},checkBudget=()=>{}}) {
  const channels={list:createReadChannel(),detail:createReadChannel(),part:createReadChannel()};
  let state=freezeJson({items:[],next:null,listSnapshot:null,listAsOf:null,status:'idle',detail:null,part:null,pageKeys:[],chars:0,total:null,partNext:null,partSnapshot:null,partAsOf:null,complete:false,error:null});
  let releases=[];
  const publish=patch=>{const next={...state,...patch};checkBudget(next);state=freezeJson(next);onChange(state);};
  const fail=error=>publish({status:'error',error:{code:error.code||'connection_unavailable',reason:error.reason||null}});
  const clear=()=>{releases.forEach(release=>release());releases=[];};
  async function readPart(options,append) {
    const ticket=channels.part.begin(state.detail.data.snapshot.prompt_snapshot_id+':'+state.part.section_id);publish({status:'reading',error:null});
    await channels.part.settle(ticket,signal=>api.read('snapshots.part',{...options,signal}),page=>{
      const body=page.data, end=validateSnapshotText(page,append?state.chars:0,state.part.unicode_chars);
      if(append&&(page.snapshot_id!==state.partSnapshot||page.as_of!==state.partAsOf))throw new ContractError('Snapshot text continuation changed');
      const key=cacheKey({operation:'snapshots.part',params:options,ref:{source_id:'snapshots',id:state.detail.data.snapshot.prompt_snapshot_id,type:'prompt_snapshot'},versions:{content_hash:state.part.content_hash}});
      if(!cache.set(key,page,{kind:'text'}))throw new ContractError('Reader cache budget reached');releases.push(cache.pin(key));
      publish({status:'ready',pageKeys:append?[...state.pageKeys,key]:[key],chars:end,total:body.total_chars,complete:!body.truncated,partNext:page.next.page,partSnapshot:page.snapshot_id,partAsOf:page.as_of});
    },fail);
  }
  return Object.freeze({
    snapshot:()=>state,
    invalidateList(){channels.list.cancel();publish({items:[],next:null,listSnapshot:null,listAsOf:null,status:'idle'});},
    async list({q='',append=false}={}) {
      const options=append?continuation(contracts,'snapshots.list',state.next,origin):{params:{limit:50,max_bytes:262144,...(q?{q}:{})}};
      const ticket=channels.list.begin(q);publish({status:'loading',error:null});
      await channels.list.settle(ticket,signal=>api.read('snapshots.list',{...options,signal}),page=>{if(append&&(page.snapshot_id!==state.listSnapshot||page.as_of!==state.listAsOf))throw new ContractError('Snapshot list continuation changed');publish({status:'ready',items:append?[...state.items,...page.data.items]:page.data.items,next:page.next.page,listSnapshot:page.snapshot_id,listAsOf:page.as_of});},fail);
    },
    async open(id,{append=false}={}) {
      if(!append){channels.part.cancel();clear();publish({detail:null,part:null,partSnapshot:null,partAsOf:null,pageKeys:[],chars:0,total:null,partNext:null,complete:false});}
      const options=append?continuation(contracts,'snapshots.get',state.detail.next.page,origin):{path:{id},params:{limit:100,max_bytes:262144}};
      if(append&&(options.path.id!==id||state.detail.data.snapshot.prompt_snapshot_id!==id))throw new ContractError('Snapshot directory changes object');
      const ticket=channels.detail.begin(id);publish({status:'loading',error:null});
      await channels.detail.settle(ticket,signal=>api.read('snapshots.get',{...options,signal}),page=>{if(page.data.snapshot.prompt_snapshot_id!==id)throw new ContractError('Snapshot identity changed');if(append&&(page.snapshot_id!==state.detail.snapshot_id||page.as_of!==state.detail.as_of))throw new ContractError('Snapshot metadata page changed');
        const seen=new Set(append?state.detail.data.sections.map(section=>section.section_id):[]);
        for(const section of page.data.sections){
          if(seen.has(section.section_id))throw new ContractError('Snapshot directory repeated a section');
          seen.add(section.section_id);
        }
        if(page.next.page&&!page.data.sections.length)throw new ContractError('Snapshot directory made no progress');
        publish({status:'ready',detail:append?{...page,data:{...page.data,sections:[...state.detail.data.sections,...page.data.sections]}}:page});},fail);
    },
    async select(sectionId) {
      const section=state.detail?.data.sections.find(item=>item.section_id===sectionId);if(!section)throw new ContractError('Select an existing snapshot section');
      clear();publish({part:section,pageKeys:[],chars:0,total:null,partNext:null,complete:false});
      await readPart({path:{id:state.detail.data.snapshot.prompt_snapshot_id,part:sectionId},params:{length_chars:65536,max_bytes:262144}},false);
    },
    async more() {if(!state.partNext||state.status==='reading')return;const options=continuation(contracts,'snapshots.part',state.partNext,origin);if(options.path.id!==state.detail.data.snapshot.prompt_snapshot_id||options.path.part!==state.part.section_id)throw new ContractError('Snapshot continuation changes the selected part');await readPart(options,true);},
    text({complete=false}={}) {if(complete&&!state.complete)throw new ContractError('Snapshot text is incomplete');return state.pageKeys.map(key=>{const page=cache.get(key);if(!page)throw new ContractError('Snapshot text page expired');return page.data.text;}).join('');},
    clearDetail(){channels.detail.cancel();channels.part.cancel();clear();publish({detail:null,part:null,pageKeys:[],chars:0,total:null,partNext:null,complete:false});},
    dispose(){Object.values(channels).forEach(channel=>channel.dispose());clear();},
  });
}
