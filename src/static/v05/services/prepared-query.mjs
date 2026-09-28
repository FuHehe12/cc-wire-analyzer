// feature_ids: APP-02, SEQ-03, SEQ-05
import {continuation} from './query.mjs';
import {ContractError} from './schema.mjs';

// A caller waiting for a directory must also wait for its preparation job.
// Cancelling the read stops the UI wait; it does not cancel shared derivation.
export async function readPrepared({api,contracts,operation,options,origin,signal,watchJob,onPreparing=()=>{}}) {
  for(let attempt=0;attempt<16;attempt++) {
    signal.throwIfAborted();
    const page=await api.read(operation,{...options,signal});
    if(!page.data.job)return page;
    onPreparing();
    await new Promise((resolve,reject)=>{
      const abort=()=>reject(signal.reason||new DOMException('Aborted','AbortError'));
      const finish=callback=>value=>{signal.removeEventListener('abort',abort);callback(value);};
      signal.addEventListener('abort',abort,{once:true});
      if(signal.aborted){abort();return;}
      watchJob(page.data.job,finish(resolve),finish(error=>reject(error instanceof Error?error:Object.assign(new Error('Query preparation failed'),{code:'preparation_failed'}))));
    });
    options=continuation(contracts,operation,page.next.page,origin);
  }
  throw new ContractError('Query preparation did not produce a page');
}
