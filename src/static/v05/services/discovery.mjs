// feature_ids: APP-02, APP-04, REC-04, REC-09, TOOL-07
import {createAnalysisController,analysisItems} from './analysis.mjs';
import {createReadChannel,continuation,mergeFacetPages,updateVocabulary} from './query.mjs';
import {freezeJson} from '../core/json.mjs';
import {ContractError} from './schema.mjs';
import {readPrepared} from './prepared-query.mjs';

export async function readRetainedRange({source,...options}) {
  let request={params:{source:'all',limit:100,max_bytes:262144}},snapshot=null,since=Infinity,last=-Infinity;
  const seen=new Set();
  while(true){
    const page=await readPrepared({...options,operation:'sources.list',options:request});
    // Partial evidence still has a capture time. Follow the directory to its last page.
    if(!page.snapshot_id||(snapshot&&snapshot!==page.snapshot_id))throw new ContractError('Retained source snapshot is missing or changed');
    if(page.truncated&&!page.next.page)throw new ContractError('Retained source directory is incomplete');
    snapshot=page.snapshot_id;
    for(const row of page.data.items){
      if(source!=='all'&&(source==='local'?!row.local:row.source_id!==source))continue;
      if(row.step_count===0&&row.first_seen===null&&row.last_seen===null)continue;
      const range=recordedDayRange(row);if(!range)throw new ContractError('Retained source bounds are invalid');
      since=Math.min(since,Date.parse(range.since));last=Math.max(last,Date.parse(range.until));
    }
    if(!page.next.page)break;
    if(seen.has(page.next.page))throw new ContractError('Retained source pagination did not advance');
    seen.add(page.next.page);request=continuation(options.contracts,'sources.list',page.next.page,options.origin);
  }
  if(!Number.isFinite(since)||!Number.isFinite(last))throw Object.assign(new Error('No retained records'),{code:'empty_range'});
  return {source,since:new Date(since).toISOString(),until:new Date(last).toISOString()};
}
export function createDiscoveryController({api,contracts,origin,watchJob,authorized=false,onChange=()=>{},onError=()=>{}}){
  let state=freezeJson({sources:null,dates:null,facets:null,vocabulary:null,counts:null}),baseline=null,disposed=false;const channels={counts:createReadChannel(),vocabulary:createReadChannel()};
  const publish=patch=>{if(!disposed){state=freezeJson({...state,...patch});onChange(state);}};
  const controllers=Object.fromEntries([['sources','sources.list'],['dates','sources.dates'],['facets','ui.filters.get']].map(([key,operation])=>[key,createAnalysisController({api,contracts,origin,watchJob,operation,maxBytes:2*1024*1024,onError,onChange:model=>publish({[key]:model})})]));
  return Object.freeze({snapshot:()=>state,
    sources(){return contracts.has('sources.list')?controllers.sources.run({scope:{source:'all'}}):Promise.resolve();},
    dates(id){controllers.dates.clear();if(!id)return Promise.resolve();return controllers.dates.run({scope:{source:id},path:{id}});},
    facets(scope){controllers.facets.clear();return authorized&&contracts.has('ui.filters.get')?controllers.facets.run({scope}):Promise.resolve();},
    more(key){return controllers[key]?.more();},cancel(key){controllers[key]?.cancel();},
    baseline(id){if(baseline===id)return;baseline=id;channels.counts.cancel();publish({counts:null});},
    async count({retry=false,catalogRevision=null}={}){
      if(!baseline||!authorized||!contracts.has('ui.steps.changes')||state.counts?.status==='loading'||state.counts?.status==='error'&&!retry)return;
      const previous=state.counts;if(!retry&&catalogRevision!==null&&previous?.status==='ready'&&!previous.next&&previous.catalogRevision===catalogRevision)return;
      const link=previous?.next,seenRevision=link?previous.catalogRevision:catalogRevision,id=baseline,ticket=channels.counts.begin(id);publish({counts:{...previous,baseline:id,status:'loading'}});
      const options=link?continuation(contracts,'ui.steps.changes',link,origin):{params:{snapshot_id:id,limit:100,max_bytes:65536}};
      await channels.counts.settle(ticket,signal=>api.read('ui.steps.changes',{...options,signal}),page=>{if(id!==baseline)return;if(link&&(page.snapshot_id!==previous.snapshotId||page.as_of!==previous.asOf))throw new ContractError('New-record count changed its count snapshot');publish({counts:{baseline:id,catalogRevision:seenRevision,status:'ready',...page.data,next:page.next.page,snapshotId:page.snapshot_id,asOf:page.as_of,error:null}});},error=>{publish({counts:{...previous,baseline:id,status:'error',error:{code:error.code||'connection_unavailable'}}});onError(error);});
    },
    async vocabulary(){if(!contracts.has('vocabulary.get'))return;const ticket=channels.vocabulary.begin('vocabulary');await channels.vocabulary.settle(ticket,signal=>api.read('vocabulary.get',{params:state.vocabulary?{version:state.vocabulary.version}:{},signal}),page=>publish({vocabulary:updateVocabulary(state.vocabulary,page.data)}),onError);},
    dispose(){disposed=true;Object.values(controllers).forEach(controller=>controller.dispose());Object.values(channels).forEach(channel=>channel.dispose());},
  });
}
export const discoveryItems=(state,key)=>analysisItems(state?.[key]);
export function discoveryFacets(state){return (state?.facets?.pages||[]).reduce((previous,page)=>mergeFacetPages(previous,page.data),null)?.facets||[];}
export function termLabel(vocabulary,group,value,language){return vocabulary?.terms.find(term=>term.key===`${group}.${value}`)?.labels[language]||String(value??'—');}
export function recordedDayRange(day){if(!day?.first_seen||!day.last_seen)return null;const since=Date.parse(day.first_seen),last=Date.parse(day.last_seen);if(!Number.isFinite(since)||!Number.isFinite(last)||last<since)return null;return {source:day.source_id,since:new Date(since).toISOString(),until:new Date(last+1).toISOString()};}
