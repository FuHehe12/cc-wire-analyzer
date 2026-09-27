// feature_ids: PRO-05, SEQ-05, TOOL-07, APP-02
import {freezeJson, objectRef} from './json.mjs';

// Full in-memory return points include search/focus, but are never URL/storage
// values. The URL router separately projects its explicit safe whitelist.
export function createWorkspaceNavigation({onNavigate = () => {}} = {}) {
  let current = null, temporaryOrigin = null, disposed = false;
  const back = [], forward = [];
  const snapshot = value => {
    const item = freezeJson(value);
    if (!item.route || typeof item.route.path !== 'string') throw new TypeError('Navigation needs a route');
    return item;
  };
  const emit = () => { onNavigate(current); return current; };
  const push = (stack, item) => { if (item) stack.push(item); if (stack.length > 30) stack.shift(); };
  const guard = () => { if (disposed) throw new Error('Navigation is disposed'); };
  return Object.freeze({
    snapshot: () => freezeJson({current, canBack: back.length > 0, canForward: forward.length > 0, canReturn: temporaryOrigin !== null}),
    savePosition(value) { guard(); current = snapshot(value); },
    navigate(value, {replace = false} = {}) { guard(); if (!replace) push(back, current); current = snapshot(value); forward.length = 0; temporaryOrigin = null; return emit(); },
    back() { guard(); if (!back.length) return current; push(forward, current); current = back.pop(); temporaryOrigin = null; return emit(); },
    forward() { guard(); if (!forward.length) return current; push(back, current); current = forward.pop(); temporaryOrigin = null; return emit(); },
    locateTimeline({sessionRef, stepRef, occurrenceId = null, lane = null}) {
      guard(); const session = objectRef(sessionRef), step = objectRef(stepRef);
      if (session.type !== 'session' || step.type !== 'step' || session.source_id !== step.source_id) throw new TypeError('Timeline location requires matching source references');
      if (!current) throw new TypeError('Save the origin before locating');
      temporaryOrigin ||= current;
      current = freezeJson({...current, route: {path: '/recording/timeline', params: {source: session.source_id, session: session.id, step: step.id}},
        selectedRef: step, timeline: {...current.timeline, sessionRef: session, anchor: {stepRef: step, occurrenceId, lane}}});
      return emit();
    },
    returnToOrigin() { guard(); if (temporaryOrigin) { current = temporaryOrigin; temporaryOrigin = null; emit(); } return current; },
    dispose() { disposed = true; current = null; temporaryOrigin = null; back.length = 0; forward.length = 0; },
  });
}
