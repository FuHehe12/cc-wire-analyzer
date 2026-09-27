// feature_ids: PRO-05, TOOL-02, NFR-08
import {freezeJson} from '../core/json.mjs';
import {ContractError} from '../services/schema.mjs';

export function utf16ToCodePointOffset(text, offset) {
  if (typeof text !== 'string' || !text.isWellFormed() || !Number.isSafeInteger(offset) || offset < 0 || offset > text.length) throw new ContractError('Invalid text selection offset');
  if (offset > 0 && offset < text.length && /[\uD800-\uDBFF]/.test(text[offset - 1]) && /[\uDC00-\uDFFF]/.test(text[offset])) throw new ContractError('Selection splits a Unicode scalar');
  return [...text.slice(0, offset)].length;
}
export function selectionRange({startText, startOffset, startBase, endText, endOffset, endBase, totalChars, textSha256}) {
  if (![startBase, endBase, totalChars].every(n => Number.isSafeInteger(n) && n >= 0) || !/^[a-f0-9]{64}$/i.test(textSha256)) throw new ContractError('Selection needs the original text identity');
  const start = startBase + utf16ToCodePointOffset(startText, startOffset);
  const end = endBase + utf16ToCodePointOffset(endText, endOffset);
  if (start >= end || end > totalChars) throw new ContractError('Invalid selection range');
  return freezeJson({start_chars: start, end_chars: end, text_sha256: textSha256});
}
export function createTextAccumulator({partId, totalChars, maxChars = 8 * 1024 * 1024}) {
  if (typeof partId !== 'string' || !Number.isSafeInteger(totalChars) || totalChars < 0 || !Number.isSafeInteger(maxChars) || maxChars < 0) throw new ContractError('Invalid text part bounds');
  let offset = 0, complete = false;
  const chunks = [];
  return Object.freeze({
    append(page) {
      if (complete || page.part_id !== partId || page.total_chars !== totalChars || page.offset_chars !== offset || typeof page.text !== 'string' || !page.text.isWellFormed() || typeof page.is_last !== 'boolean') throw new ContractError('Text page is discontinuous or from another part');
      const size = [...page.text].length;
      const next = offset + size;
      if (next > totalChars || next > maxChars || (size === 0 && !page.is_last) || page.is_last !== (next === totalChars)) throw new ContractError('Text page completeness differs from its bounds');
      chunks.push(page.text); offset = next; complete = page.is_last;
    },
    progress: () => Object.freeze({readChars: offset, totalChars, complete}),
    text({requireComplete = true} = {}) { if (requireComplete && !complete) throw new ContractError('Cannot copy an incomplete text part'); return chunks.join(''); },
  });
}
export function createRawDecoder({totalBytes, start = 0, etag}) {
  if (!Number.isSafeInteger(totalBytes) || totalBytes < 0 || !Number.isSafeInteger(start) || start < 0 || start > totalBytes || typeof etag !== 'string' || !etag) throw new ContractError('Invalid raw identity');
  const decoder = new TextDecoder('utf-8', {fatal: true});
  let offset = start;
  let finished = false, failed = false;
  return Object.freeze({
    append(bytes, range, currentEtag) {
      if (finished || failed || !(bytes instanceof Uint8Array) || bytes.length > 1048576 || currentEtag !== etag || range.start !== offset || range.end !== offset + bytes.length || range.total !== totalBytes || range.end > totalBytes) throw new ContractError('Raw byte range is discontinuous or changed');
      try { const text = decoder.decode(bytes, {stream: true}); offset = range.end; return text; }
      catch { failed = true; throw new ContractError('Raw bytes are not valid UTF-8'); }
    },
    finish() {
      if (finished || failed || offset !== totalBytes) throw new ContractError('Raw body is incomplete');
      try { const tail = decoder.decode(); finished = true; return tail; }
      catch { failed = true; throw new ContractError('Raw bytes end in an incomplete UTF-8 sequence'); }
    },
    progress: () => Object.freeze({readUntil: offset, totalBytes, rangeComplete: finished, complete: finished && start === 0 && offset === totalBytes}),
  });
}
