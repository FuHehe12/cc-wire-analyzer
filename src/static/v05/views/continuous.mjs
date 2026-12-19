// feature_ids: PRO-05, APP-02, NFR-08
import {escapeText as e, button} from './html.mjs';
import {partLabel} from './parts.mjs';
import {defaultInlineParts, inlineId, readablePart} from '../services/inline-reader.mjs';
import {formatContent} from '../render/format.mjs';
import {inlineError} from './errors.mjs';
import {fidelityNotice, isReconstructed} from './fidelity.mjs';

function blockSemantics(part, t) {
  if (part.kind === 'reasoning') return {cls: 'block-reasoning', pill: t('kind_thinking')};
  if (['tool_use', 'tool_call', 'tool_result', 'tool_definition'].includes(part.kind)) {
    const key = part.kind === 'tool_result' ? 'kind_tool_result' : part.kind === 'tool_definition' ? 'kind_tool_definition' : 'kind_tool_use';
    return {cls: 'block-tool is-code', pill: t(key)};
  }
  if (part.role === 'user') return {cls: 'block-user', pill: t('role_user')};
  if (part.role === 'assistant' || part.direction === 'response') return {cls: 'block-assistant', pill: t('role_assistant')};
  if (['system', 'developer'].includes(part.role) || part.group === 'instructions') return {cls: 'block-system', pill: t('role_system')};
  if (part.kind === 'parameter' || part.group === 'parameters') return {cls: 'block-system is-code', pill: t('kind_parameter')};
  return {cls: '', pill: ''};
}

export function renderContinuous(state, pane, t) {
  const detail = state.readers[pane];
  if (!detail?.ref) return `<section class="reader-sheet"><div class="empty">${t('choose')}</div></section>`;
  if (state.selected && (detail.ref.id !== state.selected.id || detail.ref.source_id !== state.selected.source_id)) {
    return `<section class="reader-sheet"><div class="empty">${t('loading')}</div></section>`;
  }
  const outline = state.cache.get(detail.outlineKey), parts = outline?.data.parts || [];
  const defaults = new Set(defaultInlineParts(parts).map(inlineId));
  const display = state.readerDisplay?.[pane] || {};
  const block = (part, index) => {
    const label = partLabel(part, state.language, index);
    const item = detail.inlineParts?.[inlineId(part)];
    const hidden = !readablePart(part);
    const semantic = blockSemantics(part, t);
    let text = '', readError = null;
    try { text = state.controllers[pane].inlineText(part); } catch (error) { readError = {code: 'contract_error', message: error.message}; }
    const formatted = text && display.json ? formatContent(text, {json: true, complete: Boolean(item?.complete)}) : {text, reason: null, transformed: false};
    const shownText = formatted.transformed ? formatted.text : text;
    const value = `${pane}:${index}`;
    const open = defaults.has(inlineId(part)) || Boolean(item) || (part.direction === 'response' && ['text', 'reasoning', 'tool_call', 'tool_use'].includes(part.kind));
    const canTranslate = Boolean(text && !hidden && state.authorized && state.contracts?.has('ui.translate'));
    const canExplain = Boolean(text && !hidden && state.authorized && state.contracts?.has('ui.explain'));
    const canSnapshot = Boolean(text && !hidden && state.authorized && state.contracts?.has('ui.snapshots.create'));
    return `<details class="continuous-block ${semantic.cls}" data-inline-block="${e(value)}" ${open ? 'open' : ''}>
      <summary><span class="continuous-summary-main">${semantic.pill ? `<span class="role-pill">${e(semantic.pill)}</span>` : ''}<strong>${e(label.identity)}</strong></span><small>${e(label.size)}</small></summary>
      ${part.kind === 'reasoning' ? `<p class="muted">${t('returned_thinking')}</p>` : ''}
      ${hidden ? `<p class="coverage">${t(part.kind === 'media' ? 'kind_media' : 'visibility_' + (part.field === 'signature_ref' ? 'signature' : part.visibility))}</p>` : `${inlineError(item?.error || readError, state, t)}${shownText ? `<pre ${formatted.transformed ? '' : `data-inline-pane="${e(value)}"`}><span>${e(shownText)}</span></pre>` : item?.status === 'loading' ? `<p role="status">${t('loading')}</p>` : part.preview ? `<p class="muted">${e(part.preview)}…</p>` : ''}
      <div class="read-controls"><small>${t('loaded')} ${item?.readChars || 0} / ${item?.totalChars ?? part.unicode_chars ?? '—'}</small>${text ? button(t('copy_short'), 'inline-copy', value, 'class="raised"') : ''}${canTranslate ? button(t('translate'), 'inline-model-review', `translate:${value}`, 'class="raised"') : ''}${canExplain ? button(t('explain'), 'inline-model-review', `explain:${value}`, 'class="raised"') : ''}${canSnapshot ? button(t('snapshot_part'), 'inline-snapshot-part', value, 'class="subtle-btn"') : ''}${!item || item.status === 'error' || (item.status === 'cancelled' && !item.next) ? button(t('read_block'), 'inline-read', value, 'class="raised"') : ''}${item?.next ? button(t('more'), 'inline-more', value, `class="raised" ${item.status === 'loading' ? 'disabled' : ''}`) : ''}${button(t('choose_part'), 'part', value, 'class="subtle-btn"')}</div>`}
      ${part.completeness && part.completeness !== 'complete' ? `<small class="coverage">${t('reader_incomplete')}</small>` : ''}</details>`;
  };
  const rows = parts.map((part, index) => ({part, index}));
  const current = rows.filter(({part}) => defaults.has(inlineId(part)) || (part.direction === 'response' && ['text', 'reasoning', 'tool_call', 'tool_use', 'tool_result', 'media'].includes(part.kind)))
    .sort((a, b) => (a.part.direction === 'response') - (b.part.direction === 'response') || (a.part.candidate_index ?? 0) - (b.part.candidate_index ?? 0) || (a.part.message_index ?? 0) - (b.part.message_index ?? 0) || (a.part.ordinal ?? 0) - (b.part.ordinal ?? 0));
  const earlier = rows.filter(row => !current.includes(row));
  return `<section class="reader-sheet continuous-sheet"><header class="reader-header"><strong class="reader-title">${t(pane === 'preview' ? 'quick' : pane)}</strong><div class="reader-actions">${pane === 'preview' && outline?.data.step?.session_id ? button(t('locate_conversation'), 'locate-conversation', '', 'class="raised"') : ''}${button(t('format_json'), 'reader-format', pane, `class="raised" aria-pressed="${Boolean(display.json)}"`)}${pane === 'preview' ? button(t('full'), 'full', '', 'class="raised"') : ''}${button(t('choose_part'), 'reader-mode', pane, 'class="raised"')}${button(t('raw'), 'raw', pane, `class="raised" ${isReconstructed(outline?.data.step) ? 'disabled' : ''}`)}</div></header>
    ${fidelityNotice(outline?.data.step, t)}${inlineError(detail.error, state, t)}<div class="continuous-body" data-scroll="reader-${pane}">
    ${current.map(({part, index}) => block(part, index)).join('')}${earlier.length ? `<details class="earlier-context"><summary>${t('earlier_context')} · ${earlier.length}</summary><div class="earlier-context-list">${earlier.map(({part, index}) => block(part, index)).join('')}</div></details>` : ''}
    ${!parts.length && !detail.error ? `<p class="empty">${t(detail.outlineStatus === 'loading' ? 'loading' : 'no_parts')}</p>` : ''}${detail.outlineNext ? button(t('directory_more'), 'directory-more', pane, 'class="raised"') : ''}</div></section>`;
}
