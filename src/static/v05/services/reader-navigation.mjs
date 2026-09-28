// feature_ids: PRO-05, SEQ-05, TOOL-04
import {ContractError} from './schema.mjs';
export async function selectContentPart(controllers,cache,{stepId,partId,field,snapshotId=null}){
  for(const pane of ['request','response']){
    const controller=controllers[pane];if(!controller)continue;
    while(true){const state=controller.snapshot(),outline=cache.get(state.outlineKey);
      if(state.ref?.id!==stepId||!outline||(snapshotId&&outline.snapshot_id!==snapshotId))throw new ContractError('Part navigation no longer belongs to this reading session');
      const part=outline.data.parts.find(item=>item.part_id===partId&&item.field===field);
      if(part){await controller.select(partId,field);return pane;}
      if(!state.outlineNext)break;
      if(state.outlineStatus==='loading')throw Object.assign(new Error('Wait for the current directory read'),{code:'busy'});
      const length=outline.data.parts.length;await controller.moreOutline();const next=controller.snapshot();
      if(next.error||next.outlineStatus==='cancelled'||next.ref?.id!==stepId||cache.get(next.outlineKey)?.data.parts.length<=length)throw new ContractError('Content directory reading stopped before the target');
    }
  }
  throw Object.assign(new Error('The content reference is absent from the complete directory'),{code:'not_found'});
}
