// feature_ids: APP-02, NFR-10
import {escapeText as e} from './html.mjs';
export function inlineError(error,state,t){if(!error)return '';const local=state.contracts?.guide?.errors?.find(item=>item.code===error.code)?.messages?.[state.language];return `<div class="error" role="alert"><strong>${e(local||t('failed'))}</strong> · ${e(error.code)}${error.message&&error.message!==local?`<p>${e(error.message)}</p>`:''}${error.reason?`<p>${e(error.reason)}</p>`:''}${error.requestId?`<small class="mono">${e(error.requestId)}</small>`:''}</div>`;}
