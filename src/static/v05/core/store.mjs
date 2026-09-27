// feature_ids: APP-02, NFR-08
import {freezeJson} from './json.mjs';

export function createStore(reducer, initial) {
  let state = freezeJson(initial);
  const listeners = new Set();
  let reducing = false;
  return Object.freeze({
    getState: () => state,
    dispatch(action) {
      if (reducing) throw new Error('A reducer cannot dispatch recursively');
      const previous = state;
      try { reducing = true; const next = reducer(state, freezeJson(action)); if (next !== state) state = freezeJson(next); }
      finally { reducing = false; }
      if (state !== previous) for (const listener of [...listeners]) listener(state, previous);
      return state;
    },
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
  });
}
