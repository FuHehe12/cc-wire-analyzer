// feature_ids: APP-02, SEQ-05
// Drag-to-resize handler for the vertical/horizontal workspace split divider.
export function clampSplitFraction(value) {
  if (!Number.isFinite(value)) return 0.42;
  return Math.round(Math.min(0.7, Math.max(0.2, value)) * 100) / 100;
}

export function installSplitResize({root, getMode, onPreview, onCommit}) {
  let active = null;
  const onMove = event => {
    if (!active) return;
    const rect = active.split.getBoundingClientRect();
    const total = active.side ? rect.width : rect.height;
    if (total <= 0) return;
    const offset = active.side ? event.clientX - rect.left : event.clientY - rect.top;
    const ratio = clampSplitFraction(offset / total);
    active.ratio = ratio;
    onPreview(ratio);
  };
  const onUp = () => {
    if (!active) return;
    active.divider.classList.remove('dragging');
    const ratio = active.ratio;
    active = null;
    window.removeEventListener('pointermove', onMove);
    window.removeEventListener('pointerup', onUp);
    window.removeEventListener('pointercancel', onUp);
    if (ratio !== null) onCommit(ratio);
  };
  const onDown = event => {
    const divider = event.target?.closest?.('[data-divider="split"]');
    if (!divider || event.button > 0) return;
    const split = divider.closest('.split');
    if (!split) return;
    event.preventDefault();
    divider.classList.add('dragging');
    active = {divider, split, side: getMode() === 'side', ratio: null};
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  };
  root.addEventListener('pointerdown', onDown);
  return () => {
    onUp();
    root.removeEventListener('pointerdown', onDown);
  };
}
