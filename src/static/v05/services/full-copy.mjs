// feature_ids: APP-02, PRO-05, TOOL-02, TOOL-03
import {ContractError} from './schema.mjs';
export async function loadCompleteText(controller,kind='step',{signal}={}) {
  const read=()=>{const s=controller.snapshot();return kind==='step'?{id:s.ref?.id,part:[s.part?.part_id,s.part?.field].join(':'),position:s.readChars,next:s.next,complete:s.complete,status:s.status,error:s.error}:kind==='snapshot'?{id:s.detail?.data.snapshot.prompt_snapshot_id,part:s.part?.section_id,position:s.chars,next:s.partNext,complete:s.complete,status:s.status,error:s.error}:{id:s.jobId,part:s.selected?.part_no,position:s.chars,next:s.nextOffset!==null,complete:s.nextOffset===null&&s.total!==null,status:s.status,error:s.error};};
  const original=read();if(!original.id||original.part===undefined||['loading','reading','preparing'].includes(original.status))throw Object.assign(new Error('Wait for the current read to finish'),{code:'busy'});
  while(true){signal?.throwIfAborted();const before=read();
    if(before.id!==original.id||before.part!==original.part||before.error||before.status==='cancelled')throw new ContractError('The selected content changed or reading stopped');
    if(before.complete)return kind==='step'?controller.loadedText({requireComplete:true}):kind==='snapshot'?controller.text({complete:true}):controller.text();
    if(!before.next)throw new ContractError('Incomplete text has no continuation');
    await controller.more();signal?.throwIfAborted();const after=read();
    if(after.position<=before.position&&!after.complete)throw new ContractError('Text continuation did not progress');
  }
}
