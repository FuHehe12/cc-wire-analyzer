// feature_ids: APP-02, PRO-05, NFR-08
// The webview's native edit menu is not required for selection copy or paste.
export function installEditing({root,host=globalThis,t,onError=()=>{}}){
  const doc=root.ownerDocument;let menu=null,returnFocus=null;
  const close=()=>{menu?.remove();menu=null;returnFocus?.focus?.({preventScroll:true});returnFocus=null;};
  const editable=node=>node?.matches('textarea,input:not([type="checkbox"]):not([type="radio"]):not([type="file"]):not([type="button"]):not([type="submit"])')&&!node.disabled&&!node.readOnly;
  async function copy(text){try{await host.navigator.clipboard.writeText(text);}catch(error){onError(t('copy_failed'));}}
  const selection=target=>{
    if(editable(target)&&target.type!=='password'&&Number.isInteger(target.selectionStart))return target.value.slice(target.selectionStart,target.selectionEnd);
    return host.getSelection()?.toString()||'';
  };
  const context=event=>{
    const target=event.target,text=selection(target),paste=editable(target);if(!text&&!paste)return;
    event.preventDefault();close();returnFocus=target;menu=doc.createElement('div');menu.className='editing-menu';menu.setAttribute('role','menu');
    const item=(label,action)=>{const button=doc.createElement('button');button.type='button';button.setAttribute('role','menuitem');button.textContent=label;button.addEventListener('click',()=>{close();Promise.resolve(action()).catch(()=>onError(t('paste_failed')));});menu.append(button);};
    if(text)item(t('copy_selection'),()=>copy(text));
    if(paste){const id=target.id,start=target.selectionStart,end=target.selectionEnd;
      item(t('paste'),async()=>{const value=await host.navigator.clipboard.readText(),current=id?doc.getElementById(id):target;if(!current?.isConnected||!editable(current))return;
        if(typeof current.setRangeText==='function'&&Number.isInteger(start)&&Number.isInteger(end)&&['text','search','url','tel','password',undefined].includes(current.type))current.setRangeText(value,start,end,'end');else if(current.tagName==='TEXTAREA')current.setRangeText(value,start,end,'end');else current.value=value;
        current.dispatchEvent(new Event('input',{bubbles:true}));current.focus();
      });
    }
    doc.body.append(menu);const zoom=parseFloat(host.getComputedStyle(doc.documentElement).zoom)||1,rect=menu.getBoundingClientRect();menu.style.left=`${Math.max(0,Math.min(event.clientX,host.innerWidth-rect.width))/zoom}px`;menu.style.top=`${Math.max(0,Math.min(event.clientY,host.innerHeight-rect.height))/zoom}px`;menu.querySelector('button')?.focus();
  };
  const outside=event=>{if(menu&&!menu.contains(event.target))close();};
  const keyboard=event=>{
    if(menu){if(event.key==='Escape'){event.preventDefault();close();}else if(['ArrowDown','ArrowUp','Tab'].includes(event.key)){event.preventDefault();const buttons=[...menu.querySelectorAll('button')],current=buttons.indexOf(doc.activeElement),direction=event.key==='ArrowUp'||event.shiftKey?-1:1;buttons[(current+direction+buttons.length)%buttons.length]?.focus();}return;}
    if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='c'&&!editable(event.target)&&root.contains(event.target)){const text=selection(event.target);if(text){event.preventDefault();copy(text);}}
  };
  root.addEventListener('contextmenu',context);doc.addEventListener('pointerdown',outside);doc.addEventListener('keydown',keyboard);
  return ()=>{close();root.removeEventListener('contextmenu',context);doc.removeEventListener('pointerdown',outside);doc.removeEventListener('keydown',keyboard);};
}
