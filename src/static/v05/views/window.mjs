// feature_ids: APP-02, NFR-08
// Fixed table rows only; variable-height transcript and graph cards do not use it.
export function rowWindow(total, scrollTop, rowHeight, viewportHeight, overscan = 12) {
  if(![total,scrollTop,rowHeight,viewportHeight,overscan].every(Number.isFinite)||total<0||rowHeight<=0||viewportHeight<0||scrollTop<0)throw new TypeError('Invalid virtual row bounds');
  const start=Math.min(Math.max(0,total-1),Math.max(0,Math.floor(scrollTop/rowHeight)-overscan));
  const end=Math.min(total,start+Math.ceil(viewportHeight/rowHeight)+overscan*2);
  return {start,end,top:start*rowHeight,bottom:Math.max(0,(total-end)*rowHeight)};
}
