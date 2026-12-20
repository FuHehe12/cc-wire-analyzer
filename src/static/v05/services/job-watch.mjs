// feature_ids: APP-02, REC-09, SEQ-05
import {ContractError} from './schema.mjs';
// Several query continuations may wait for the same service job.
export function createJobWatcher({poller,read,onJob,onError,onTerminalFailure}) {
  const entries=new Map();
  const active=job=>['queued','running','cancelling'].includes(job.state);
  function deliver(entry,kind,value) {
    for(const listener of entry.listeners)Promise.resolve().then(()=>listener[kind]?.(value)).catch(onError);
  }
  function close(id,entry) {entry.stop();entries.delete(id);}
  return Object.freeze({
    // A shared rebuild is readable by ID but absent from the UI-owned list.
    inspect(id,channel) {
      const ticket=channel.begin(id);
      return channel.settle(ticket,signal=>read(id,signal),({data})=>{
        if(data.job_id!==id)throw new ContractError('Unexpected job identifier');
        if(active(data)&&!entries.has(id))this.watch(data);
        else onJob(data);
      },onError);
    },
    watch(job,finished=()=>{},failed=()=>{}) {
      onJob(job);
      const found=entries.get(job.job_id);
      if(found){found.listeners.push({finished,failed});return;}
      const entry={listeners:[{finished,failed}],failures:0,stop:()=>{}};
      entries.set(job.job_id,entry);
      entry.stop=poller.subscribe(`job:${job.job_id}`,{read:signal=>read(job.job_id,signal),isTerminal:page=>!active(page.data)},{
        received:page=>{
          entry.failures=0;onJob(page.data);
          if(active(page.data))return;
          close(job.job_id,entry);
          if(page.data.state==='succeeded')deliver(entry,'finished',page.data);
          else{deliver(entry,'failed',page.data);onTerminalFailure(page.data);}
        },
        failed:error=>{
          entry.failures++;const domain=error.envelope?.error;
          if(error.code==='contract_invalid'||(domain&&(!domain.retryable||domain.action?.kind!=='retry_later'||entry.failures>1)))close(job.job_id,entry);
          deliver(entry,'failed',error);onError(error);
        },
      });
    },
    dispose(){for(const entry of entries.values())entry.stop();entries.clear();},
  });
}
