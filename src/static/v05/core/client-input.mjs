// feature_ids: CON-01, APP-02, NFR-07
export function clientDraft(profile,{client='claude',executable_id='',cwd_token='',uuid=()=>globalThis.crypto.randomUUID()}={}){
  const argv=profile?.argv||[],resumeIndex=argv.indexOf(profile?.client==='opencode'?'--session':'--resume');
  return {...(profile||{profile_id:uuid(),client,executable_id,cwd_token,client_profile:null,capture:true}),continue:argv.includes('--continue'),resume:resumeIndex>=0?argv[resumeIndex+1]||'':'',upstreams_text:Object.entries(profile?.upstreams||{}).map(([key,url])=>`${key}=${url}`).join('\n')};
}
export function clientProfile(draft){
  const upstreams={};for(const row of draft.upstreams_text.split('\n')){if(!row.trim())continue;const index=row.indexOf('=');if(index<=0)throw new TypeError('Each upstream override needs key=URL');const key=row.slice(0,index).trim(),url=row.slice(index+1).trim();if(Object.hasOwn(upstreams,key))throw new TypeError('Duplicate upstream key');Object.defineProperty(upstreams,key,{value:url,enumerable:true,writable:true,configurable:true});}
  const argv=[];if(draft.continue&&draft.client!=='dsh')argv.push('--continue');if(draft.resume.trim())argv.push(draft.client==='opencode'?'--session':'--resume',draft.resume.trim());
  return {profile_id:draft.profile_id,client:draft.client,executable_id:draft.executable_id,cwd_token:draft.cwd_token,client_profile:draft.client_profile?.trim()||null,argv,capture:draft.capture,upstreams};
}
