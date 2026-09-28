// feature_ids: APP-01, APP-02, NFR-08
import {escapeText as e} from './html.mjs';

export function panelError(error,state,t){
  const known=token=>{
    if(typeof token!=='string'||!/^[a-z][a-z0-9_]{0,99}$/.test(token))return null;
    for(const key of [`fault_${token}`,token])try{const value=t(key);if(value&&value!==key)return value;}catch{}
    return null;
  };
  const code=error?.code||'client_error';
  const label=known(error?.reason)||known(code)||state.contracts?.guide?.errors?.find(item=>item.code===code)?.messages?.[state.language||'zh']||t('fault_unknown');
  return `${e(label)} <small class="mono">(${e(code)})</small>`;
}
