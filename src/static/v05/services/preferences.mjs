// feature_ids: APP-02, SEQ-05, NFR-07
import {preferenceChanges} from '../core/display.mjs';
import {stableJson} from '../core/json.mjs';
import {createPreferenceMirror} from '../core/preferences.mjs';
import {compileSchema} from './schema.mjs';

export function applyDisplay(state,value) {
  if(!value?.display)return;
  for(const key of ['appearance','language','scale'])state[key]=value[key];
  state.display=structuredClone(value.display);
  state.density=value.display.density;state.bodySize=value.display.text_size;
}
export function displayMirror(contracts,storage) {
  const props=contracts.get('ui.config.get').spec.output_schema.properties;
  const properties={version:{const:1},...Object.fromEntries(['revision','appearance','language','scale','display'].map(key=>[key,props[key]]))};
  return createPreferenceMirror({storage,validate:compileSchema({type:'object',properties,required:Object.keys(properties),additionalProperties:false})});
}
export function observeSystemAppearance(host,state,changed) {
  const media=host.matchMedia('(prefers-color-scheme: dark)');
  const update=()=>{if(state.appearance==='system')changed();};
  media.addEventListener('change',update);
  return ()=>media.removeEventListener('change',update);
}
export function createPreferenceSaver({state,timezone,write,read,mirror,onChange=()=>{},onError=()=>{},restoreWorkspace=()=>{}}) {
  let pending=null,flight=null,disposed=false;
  const differs=()=>{const value=preferenceChanges(state,timezone);return stableJson(value)!==stableJson(Object.fromEntries(Object.keys(value).map(key=>[key,state.settings[key]])));};
  async function flush() {
    let success=true;
    try {
      while(pending&&!disposed) {
        const submitted=pending;pending=null;
        try {
          const page=await write('ui.config.save',{expected_revision:state.settings.revision,changes:submitted});
          if(!page)throw Object.assign(new Error('Preferences were not saved'),{code:'capability_required'});
          if(page.data.revision>=state.settings.revision)state.settings=page.data;
          mirror?.saveConfirmed(page.data);
          if(!pending)applyDisplay(state,state.settings);
          state.settingsSaved=!pending;state.preferenceError=false;
        } catch(error) {
          success=false;pending=null;
          // A competing window may already have saved a newer revision. Read
          // that value before rollback; never silently retry and overwrite it.
          try {const page=await read();if(page.data.revision>=state.settings.revision)state.settings=page.data;}catch{/* Keep the last confirmed local value. */}
          pending=null;state.appearance=state.settings.appearance;state.language=state.settings.language;state.settingsSaved=false;
          state.preferenceError=differs();
          onError(error);
        }
        state.preferenceDirty=Boolean(pending)||state.preferenceError;onChange();
      }
    } finally {flight=null;state.preferenceDirty=Boolean(state.preferenceError);onChange();}
    return success;
  }
  return {
    save() {
      if(disposed)return Promise.resolve(false);
      if(!state.authorized||!state.settings){state.preferenceDirty=false;return Promise.resolve(false);}
      const changes=preferenceChanges(state,timezone);
      const current=Object.fromEntries(Object.keys(changes).map(key=>[key,state.settings[key]]));
      if(!flight&&stableJson(changes)===stableJson(current)){state.preferenceDirty=false;return Promise.resolve(true);}
      pending=structuredClone(changes);state.preferenceDirty=true;state.settingsSaved=false;onChange();
      if(!flight)flight=Promise.resolve().then(flush);
      return flight;
    },
    restore(){if(flight)return false;applyDisplay(state,state.settings);restoreWorkspace();state.preferenceError=false;state.preferenceDirty=false;onChange();return true;},
    dispose(){disposed=true;pending=null;},
  };
}
