// feature_ids: APP-02, APP-03, REC-09
// One scheduler per window. This never implements native controller heartbeat.
export function createPoller({setTimer = setTimeout, clearTimer = clearTimeout, onSubscriberError = error => queueMicrotask(() => { throw error; })} = {}) {
  const entries = new Map();
  let visible = true, disposed = false;
  function notify(entry, method, value) {
    for (const observer of [...entry.observers.values()]) {
      try { observer[method]?.(value); } catch (error) { onSubscriberError(error); }
    }
  }
  function schedule(entry, delay) {
    if (disposed || !entry.observers.size || entry.finished || entry.running) return;
    if (entry.timer !== null) clearTimer(entry.timer);
    entry.timer = setTimer(() => tick(entry), delay);
  }
  async function tick(entry) {
    entry.timer = null;
    if (disposed || entry.running || !entry.observers.size || entry.finished) return;
    entry.running = true;
    const controller = new AbortController(); entry.controller = controller;
    try {
      const result = await entry.read(controller.signal);
      if (!controller.signal.aborted && !disposed && entry.observers.size) {
        entry.failures = 0; entry.finished = entry.isTerminal(result);
        notify(entry, 'received', result);
      }
    } catch (error) {
      if (!controller.signal.aborted && !disposed && entry.observers.size) {
        entry.failures++;
        const domain = error.envelope?.error;
        if (error.code === 'contract_invalid' || (domain && (!domain.retryable || domain.action?.kind !== 'retry_later' || entry.failures > 1))) entry.finished = true;
        notify(entry, 'failed', error);
      }
    } finally {
      entry.running = false; entry.controller = null;
      const delay = visible ? entry.failures ? Math.min(15000, 3000 * 2 ** Math.min(entry.failures - 1, 3)) : entry.interval : 15000;
      schedule(entry, delay);
    }
  }
  return Object.freeze({
    subscribe(key, {read, interval = 3000, isTerminal = () => false}, observer) {
      if (disposed || typeof key !== 'string' || typeof read !== 'function' || !Number.isSafeInteger(interval) || interval < 1000 || interval > 15000) throw new TypeError('Invalid poll subscription');
      let entry = entries.get(key);
      if (!entry) { entry = {key, read, interval, isTerminal, observers: new Map(), running: false, finished: false, failures: 0, timer: null, controller: null}; entries.set(key, entry); }
      const subscription = Symbol(); entry.observers.set(subscription, observer);
      if (entry.timer === null && !entry.running && !entry.finished) schedule(entry, 0);
      let removed = false;
      return () => {
        if (removed) return;
        removed = true; entry.observers.delete(subscription);
        if (!entry.observers.size) { if (entry.timer !== null) clearTimer(entry.timer); entry.controller?.abort(); entries.delete(key); }
      };
    },
    setVisible(value) {
      if (visible === Boolean(value)) return;
      visible = Boolean(value);
      for (const entry of entries.values()) schedule(entry, visible ? 0 : 15000);
    },
    refresh(key) { const entry = entries.get(key); if (entry) { entry.finished = false; schedule(entry, 0); } },
    dispose() { disposed = true; for (const entry of entries.values()) { if (entry.timer !== null) clearTimer(entry.timer); entry.controller?.abort(); } entries.clear(); },
  });
}
