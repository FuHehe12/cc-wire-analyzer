import test from 'node:test';
import assert from 'node:assert/strict';
import {createReview} from '../../../src/static/v05/services/review.mjs';
import {renderReview} from '../../../src/static/v05/views/review.mjs';
import {hasUnsavedChanges} from '../../../src/static/v05/core/drafts.mjs';
import {ui} from '../../../src/static/v05/i18n/workspace.mjs';
test('cancelling a draft confirmation is not labelled as reading or previewing',()=>{
  for(const [language,label] of [['zh','取消'],['en','Cancel'],['ja','キャンセル']]){
    const t=key=>ui(key,language);
    assert.equal(t('cancel'),label);
    const html=renderReview({message:'Discard draft?'},t);
    assert.ok(html.includes('id="action-review-cancel">'+label+'</button>'));
    assert.ok(!html.includes(t('dismiss')));
  }
});
test('page review resolves only explicit confirmation, dismissals never approve, and duplicate prompts are rejected',async()=>{
  const review=createReview(),first=review.ask('Stop the reviewed recording owners?');let resolved=false;first.then(()=>resolved=true);await Promise.resolve();assert.equal(resolved,false);assert.throws(()=>review.ask('replace it'));review.dismiss();assert.equal(await first,false);
  const second=review.ask('Retry the reviewed job?');review.accept();assert.equal(await second,true);review.accept();assert.equal(review.snapshot(),null);
});
test('snapshot naming keeps valid Unicode, rejects blank or oversize names, and disposal does not write',async()=>{
  const review=createReview(),pending=review.ask('Name',{prompt:true,maxLength:3});review.edit('   ');review.accept();assert.equal(review.snapshot().invalid,true);review.edit('😀甲乙丙');review.accept();assert.equal(review.snapshot().invalid,true);review.edit(' 😀甲 ');review.accept();assert.equal(await pending,'😀甲');
  const cancelled=review.ask('Name',{prompt:true});review.edit('Draft');assert.equal(hasUnsavedChanges({review:review.snapshot()}),true);review.dispose();assert.equal(await cancelled,null);
});
test('page confirmation renders escaped messages and accessible name/error in all languages',()=>{
  for(const language of ['zh','en','ja']){const t=key=>ui(key,language),html=renderReview({prompt:true,message:'<script>untrusted</script>',maxLength:256,value:'<img>',invalid:true},t);assert.ok(!html.includes('<script>'));assert.ok(!html.includes('value="<img>'));assert.match(html,/role="dialog"/);assert.match(html,/aria-modal="true"/);assert.ok(html.includes(t('review_name_required')));}
});
