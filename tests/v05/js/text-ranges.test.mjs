// PRO-05 / TOOL-02: real Unicode/range boundaries; no DOM-selection claim.
import test from 'node:test';
import assert from 'node:assert/strict';
import {utf16ToCodePointOffset, selectionRange, createTextAccumulator, createRawDecoder} from '../../../src/static/v05/render/text-ranges.mjs';

test('emoji and combining marks use code points rather than UTF-16 units', () => {
  assert.equal(utf16ToCodePointOffset('A😀e\u0301', 3), 2);
  assert.equal(utf16ToCodePointOffset('A😀e\u0301', 5), 4);
  assert.throws(() => utf16ToCodePointOffset('A😀B', 2));
  const range = selectionRange({startText: 'A😀', startOffset: 1, startBase: 0, endText: 'e\u0301Z', endOffset: 2, endBase: 2, totalChars: 5, textSha256: 'a'.repeat(64)});
  assert.deepEqual([range.start_chars, range.end_chars], [1, 4]);
});
test('full copy requires contiguous pages from the same part and length', () => {
  const text = createTextAccumulator({partId: 'p1', totalChars: 4});
  text.append({part_id: 'p1', offset_chars: 0, total_chars: 4, text: 'A😀', is_last: false});
  assert.throws(() => text.text());
  assert.throws(() => text.append({part_id: 'p1', offset_chars: 3, total_chars: 4, text: 'B', is_last: true}));
  assert.throws(() => text.append({part_id: 'p2', offset_chars: 2, total_chars: 4, text: 'BC', is_last: true}));
  text.append({part_id: 'p1', offset_chars: 2, total_chars: 4, text: 'BC', is_last: true});
  assert.equal(text.text(), 'A😀BC'); assert.equal(text.progress().complete, true);
});
test('partial final, zero progress and excessive accumulation cannot claim completion', () => {
  const text = createTextAccumulator({partId: 'p', totalChars: 9, maxChars: 4});
  assert.throws(() => text.append({part_id: 'p', offset_chars: 0, total_chars: 9, text: 'x', is_last: true}));
  assert.throws(() => text.append({part_id: 'p', offset_chars: 0, total_chars: 9, text: '', is_last: false}));
  assert.throws(() => text.append({part_id: 'p', offset_chars: 0, total_chars: 9, text: '12345', is_last: false}));
});
test('raw decoding preserves multibyte boundaries and requires one unchanged ETag', () => {
  const bytes = new TextEncoder().encode('中😀文'); const decoder = createRawDecoder({totalBytes: bytes.length, etag: 'raw-v1'});
  let output = decoder.append(bytes.slice(0, 5), {start: 0, end: 5, total: bytes.length}, 'raw-v1');
  assert.throws(() => decoder.append(bytes.slice(5), {start: 5, end: bytes.length, total: bytes.length}, 'raw-v2'));
  output += decoder.append(bytes.slice(5), {start: 5, end: bytes.length, total: bytes.length}, 'raw-v1'); output += decoder.finish();
  assert.equal(output, '中😀文'); assert.equal(decoder.progress().complete, true);
});
test('raw gaps and malformed trailing UTF-8 stay explicit failures', () => {
  const decoder = createRawDecoder({totalBytes: 3, etag: 'v1'});
  assert.throws(() => decoder.append(new Uint8Array([65]), {start: 1, end: 2, total: 3}, 'v1'));
  assert.throws(() => decoder.finish());
  decoder.append(new Uint8Array([65, 66, 0xe4]), {start: 0, end: 3, total: 3}, 'v1');
  assert.throws(() => decoder.finish());
  assert.equal(decoder.progress().complete, false);
});
