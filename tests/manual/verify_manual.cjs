// CI/browser regression for the current generated program documentation.
// Local visual acceptance uses Cua; this script is not part of default verify_all.
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const root=path.resolve(__dirname,'../..'),out=path.join(root,'build/docs'),qa=path.join(root,'build/docs-qa');
const pages=['README.md','操作/开发与验证.md','操作/发布与恢复.md','操作/维护记录.md','使用/0.5快速上手.md','使用/0.5Agent使用.md'];
function expectedPage(source,relative){
 const links=[];
 const text=source.replace(/\]\(([^\s()?#]+\.md)\)/g,(original,href)=>{
  const target=path.posix.join(path.posix.dirname(relative),href);
  if(!pages.includes(target))return original;
  links.push(pathToFileURL(path.join(out,target.replace(/\.md$/,'.html'))).href);
  return ']('+encodeURI(href)+')';
 });
 return {text,links};
}
(async()=>{
 fs.mkdirSync(qa,{recursive:true});
 const browser=await chromium.launch({headless:true,...(process.argv.includes('--msedge')?{channel:'msedge'}:{})});
 const page=await browser.newPage(),errors=[],external=[];
 page.on('pageerror',error=>errors.push(error.message));
 await page.route('**/*',route=>{
  if(route.request().url().startsWith('file:'))return route.continue();
  external.push(route.request().url());return route.abort();
 });
 try{
  for(const [index,relative] of pages.entries()){
   await page.goto(pathToFileURL(path.join(out,relative.replace(/\.md$/,'.html'))).href);
   await page.locator('#doc h1').waitFor();
   const source=fs.readFileSync(path.join(root,'docs',relative),'utf8').replace(/\r\n/g,'\n');
   const expected=expectedPage(source,relative);
   assert.equal((await page.locator('#src').textContent()).replace(/\r\n/g,'\n'),expected.text);
   assert.deepEqual(await page.locator('#doc a[href$=".html"]').evaluateAll(links=>links.map(a=>a.href)),expected.links);
   assert.equal(await page.locator('nav.side a').count(),pages.length);
   assert.equal(await page.locator('nav.side a').filter({hasText:'旧版参考'}).count(),0);
   for(const width of [1440,390,320]){
    await page.setViewportSize({width,height:960});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),relative+' '+width);
    if(width===1440)await page.screenshot({path:path.join(qa,'page-'+index+'.png')});
   }
  }
  await page.setViewportSize({width:1440,height:960});
  await page.locator('nav.side a').first().click();
  await page.locator('#doc h1').waitFor();
  assert(page.url().endsWith('/README.html'));
  await page.locator('#doc a').filter({hasText:'0.5 快速上手'}).first().click();
  await page.locator('#doc h1').waitFor();
  assert.equal(page.url(),pathToFileURL(path.join(out,'使用/0.5快速上手.html')).href);
  assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
  fs.writeFileSync(path.join(qa,'docs-qa.json'),JSON.stringify({pages,widths:[1440,390,320],errors,external},null,2));
  console.log('PASS: current program docs render, match sources, navigate, and fit three widths offline');
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
