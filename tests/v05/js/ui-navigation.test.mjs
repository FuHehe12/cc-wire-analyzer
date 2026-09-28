import test from 'node:test';
import assert from 'node:assert/strict';
import {createUiNavigation} from '../../../src/static/v05/services/ui-navigation.mjs';
import {shouldFollow} from '../../../src/static/v05/core/follow.mjs';
import {workspaceKey} from '../../../src/static/v05/render/keyboard.mjs';
test('real browser-history adapter restores frozen query, selected reader and scroll without putting text in URL',async()=>{
  const events={},stack=[];let position=-1,cancelled=0;
  const host={location:{hash:''},addEventListener:(name,fn)=>events[name]=fn,removeEventListener:name=>delete events[name],history:{pushState(value,_,url){stack.splice(++position);stack.push({value,url});host.location.hash=url;},replaceState(value,_,url){if(position<0)position=0;stack[position]={value,url};host.location.hash=url;},back(){if(position>0){position--;events.popstate({state:stack[position].value});}},forward(){if(position+1<stack.length){position++;events.popstate({state:stack[position].value});}}}};
  const element={dataset:{scroll:'requests'},scrollTop:234,scrollLeft:8},root={querySelectorAll:()=>[element],ownerDocument:{activeElement:{id:'search'},getElementById:()=>({focus(){}})}};
  const state={view:'requests',full:false,scope:{source:'local'},filters:{q:'secret search'},readers:{},controllers:{},list:{pages:[],status:'ready'}};
  const nav=createUiNavigation({state,root,host,timezone:'UTC',cancelReads:()=>cancelled++,render(){},onError:error=>{throw error;}});nav.ready();
  await nav.perform(async()=>{state.view='settings';state.filters.q='other query';element.scrollTop=0;});assert.equal(position,1);nav.back();await Promise.resolve();
  assert.equal(state.view,'requests');assert.equal(state.filters.q,'secret search');assert.equal(element.scrollTop,234);assert.equal(cancelled,1);assert.ok(stack.every(item=>!item.url.includes('secret')&&!item.url.includes('other query')));nav.forward();await Promise.resolve();assert.equal(state.view,'settings');nav.dispose();assert.equal(events.popstate,undefined);
});
test('follow requires an active local range, top position and no selection, dialog or pending read',()=>{
  const base={followNew:true,view:'requests',tableScroll:0,scope:{source:'local',since:'2026-09-28T00:00:00Z',until:'2026-09-29T00:00:00Z'},list:{status:'ready'},discovery:{counts:{status:'ready',new_count:3}}},options={now:Date.parse('2026-09-28T12:00:00Z')};
  assert.equal(shouldFollow(base,options),true);for(const patch of [{tableScroll:1},{full:true},{review:{}},{copying:'request'},{view:'sessions'},{scope:{source:'imported'}},{list:{status:'loading'}}])assert.equal(shouldFollow({...base,...patch},options),false);assert.equal(shouldFollow(base,{...options,selection:'kept'}),false);assert.equal(shouldFollow(base,{now:Date.parse('2026-09-30')}),false);
});
test('global keyboard shortcuts never submit during composition and preserve explicit form actions',()=>{
  let submitted=0,focused=0,prevented=0;const event={key:'Enter',ctrlKey:true,preventDefault:()=>prevented++,target:{closest:()=>({requestSubmit:()=>submitted++})}};
  assert.equal(workspaceKey({...event,isComposing:true},{state:{}}),false);workspaceKey(event,{state:{}});assert.equal(submitted,1);
  workspaceKey({...event,key:'k'},{state:{},root:{querySelector:()=>({focus:()=>focused++})}});assert.equal(focused,1);assert.equal(prevented,2);
});
