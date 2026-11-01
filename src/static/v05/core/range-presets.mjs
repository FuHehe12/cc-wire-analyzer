// feature_ids: APP-02, NFR-11
// Quick time ranges for the scope bar. Day presets follow the local calendar and are half-open
// [since, until). "All" comes from the retained range read from the backend, so it is recognised
// only by remembering the bounds it produced.
export const rangePresets=['today','yesterday','week','all','custom'];
const dayPresets=['today','yesterday','week'];
export function presetRange(name,now=new Date()){
  if(!dayPresets.includes(name))return null;
  const until=new Date(now);until.setHours(0,0,0,0);if(name!=='yesterday')until.setDate(until.getDate()+1);
  const since=new Date(until);since.setDate(since.getDate()-(name==='week'?7:1));
  return {since,until};
}
export function activePreset(scope,remembered,now=new Date()){
  if(!scope?.since||!scope?.until)return 'custom';
  const since=Date.parse(scope.since),until=Date.parse(scope.until);
  for(const name of dayPresets){const range=presetRange(name,now);if(range.since.getTime()===since&&range.until.getTime()===until)return name;}
  if(remembered?.name==='all'&&Date.parse(remembered.since)===since&&Date.parse(remembered.until)===until)return 'all';
  return 'custom';
}
