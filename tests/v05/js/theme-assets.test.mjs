import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,readdirSync,existsSync} from 'node:fs';
const base=new URL('../../../src/static/v05/styles/',import.meta.url);
const tokens=readFileSync(new URL('tokens.css',base),'utf8');
const declarations=text=>Object.fromEntries([...text.matchAll(/--([a-z0-9-]+)\s*:\s*([^;}]+)/gi)].map(([,key,value])=>[key,value.trim()]));
const luminance=hex=>{const rgb=hex.replace('#','').match(/../g).map(value=>parseInt(value,16)/255).map(value=>value<=.04045?value/12.92:((value+.055)/1.055)**2.4);return .2126*rgb[0]+.7152*rgb[1]+.0722*rgb[2];};
const contrast=(a,b)=>{const values=[luminance(a),luminance(b)].sort((x,y)=>y-x);return (values[0]+.05)/(values[1]+.05);};
test('formal B styles reference defined tokens and packaged fonts, without component color literals',()=>{
  const declared=declarations(tokens);
  for(const file of readdirSync(base).filter(name=>name.endsWith('.css'))){const text=readFileSync(new URL(file,base),'utf8');for(const match of text.matchAll(/var\(--([a-z0-9-]+)([^)]*)\)/gi)){assert.ok(Object.hasOwn(declared,match[1]),`${file}: ${match[1]}`);assert.equal(match[2].trim(),'','No hidden token fallback');}if(file!=='tokens.css')assert.ok(!/#[a-f\d]{3,8}\b|\brgba?\(/i.test(text),`${file}: direct color`);}
  for(const [,url]of tokens.matchAll(/url\('([^']+)'\)/g))assert.ok(existsSync(new URL(url,base)),url);
});
test('registered formal B foreground/background pairs meet static WCAG text contrast in both palettes',()=>{
  const light=declarations(tokens.match(/:root\s*\{([\s\S]*?)\}/)[1]);
  const dark={...light,...declarations(tokens.match(/:root\[data-theme='dark'\]\s*\{([\s\S]*?)\}/)[1])};
  for(const [name,palette]of [['light',light],['dark',dark]]){
    const pairs=[...['surface','surface-soft','surface-head','selected','hover','paper-well','canvas'].flatMap(bg=>[['ink',bg],['muted',bg]]),['accent-text','accent'],['danger','danger-bg'],['warning','warning-bg'],['good','surface']];
    for(const [fg,bg]of pairs)assert.ok(contrast(palette[fg],palette[bg])>=4.5,`${name}: ${fg}/${bg}`);
  }
  assert.ok(contrast('#777777','#ffffff')<4.5,'Bad-pair self-test must fail the text threshold');
});
