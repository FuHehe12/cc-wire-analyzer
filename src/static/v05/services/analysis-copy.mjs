// feature_ids: APP-02, TOOL-01, TOOL-03
import {ContractError} from './schema.mjs';
import {stableJson} from '../core/json.mjs';
export async function completeAnalysisText(controller,{signal}={}){
  const initial=controller.snapshot(),snapshot=initial.snapshotId;
  const content=page=>page.data.content||page.data;
  const first=initial.pages[0]&&content(initial.pages[0]);
  const identity=page=>stableJson(page.data);
  const originalIdentity=initial.pages[0]&&identity(initial.pages[0]);
  if(!first||first.offset_chars!==0||typeof first.text!=='string')throw new ContractError('Full copy requires a text part starting at zero');
  while(true){signal?.throwIfAborted();const current=controller.snapshot();
    if(current.snapshotId!==snapshot||!current.pages[0]||identity(current.pages[0])!==originalIdentity||current.error||['cancelled','loading','preparing'].includes(current.status))throw new ContractError('The original content is no longer ready');
    if(!current.next){const text=current.pages.map(page=>content(page).text).join('');if([...text].length!==first.total_chars)throw new ContractError('Full copy is missing characters');return text;}
    await controller.more();if(controller.snapshot().pages.length<=current.pages.length)throw new ContractError('Text continuation did not progress');
  }
}
