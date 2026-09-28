// feature_ids: PRO-05, SEQ-05, NFR-08
import {ApiError} from './errors.mjs';

export async function openPanorama({controllers,cache,ref,snapshotId=null,fresh=false,current=()=>true,selectFirst=()=>{}}){
  // Hide and cancel both old panes before resolving the new frozen outline.
  for(const pane of ['request','response'])controllers[pane].reset();
  let outline=controllers.preview.snapshot();
  if(fresh||outline.ref?.id!==ref.id||outline.ref?.source_id!==ref.source_id||!outline.outlineKey||
    (snapshotId&&cache.get(outline.outlineKey)?.snapshot_id!==snapshotId)){
    await controllers.preview.open(ref,{snapshotId});
    if(!current())return false;
    outline=controllers.preview.snapshot();
  }
  if(outline.error){
    if(outline.error.envelope)throw new ApiError(outline.error.envelope,outline.error.status);
    throw Object.assign(new Error(outline.error.message||outline.error.code),outline.error);
  }
  const page=cache.get(outline.outlineKey);
  if(!page)return false;
  await Promise.all(['request','response'].map(async pane=>{
    await controllers[pane].open(ref,{direction:pane,snapshotId:page.snapshot_id});
    if(current())await selectFirst(pane);
  }));
  return current();
}
