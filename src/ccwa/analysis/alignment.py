# feature_ids: TOOL-03
"""Align line boundaries with bounded text windows; emit exact original ranges."""
from difflib import SequenceMatcher
from itertools import accumulate

ALGORITHM = "section_line_aligned_v4"
WINDOW = 65536
RESYNC_BYTES = 2097152
RESYNC_LINES = 32768
LONG_LINE = 8192
INLINE_LIMIT = 4194304
SLICE = 1048576
ANCHOR = 512
SCAN = 4096
DEPTH = 12


def trimmed(a, b, a0, a1, b0, b1):
    while a0 < a1 and b0 < b1:
        n = min(4096, a1-a0, b1-b0)
        first, second = a.peek(a0, n), b.peek(b0, n)
        shared = n if first == second else next(i for i, pair in enumerate(zip(first, second)) if pair[0] != pair[1])
        a0 += shared; b0 += shared
        if shared < n:
            break
    while a0 < a1 and b0 < b1:
        n = min(4096, a1-a0, b1-b0)
        first, second = a.peek(a1-n, n), b.peek(b1-n, n)
        shared = n if first == second else next(i for i, pair in enumerate(zip(reversed(first), reversed(second))) if pair[0] != pair[1])
        a1 -= shared; b1 -= shared
        if shared < n:
            break
    return a0, a1, b0, b1


def fragments(a, b, a0, a1, b0, b1):
    a0, a1, b0, b1 = trimmed(a, b, a0, a1, b0, b1)
    while a0 < a1 or b0 < b1:
        ae, be = min(a1, a0+4096), min(b1, b0+4096)
        yield {"operation": "insert" if a0 == ae else "delete" if b0 == be else "replace",
            "a_start": a0, "a_end": ae, "b_start": b0, "b_end": be,
            "a_text": a.peek(a0, ae-a0), "b_text": b.peek(b0, be-b0)}
        a0, b0 = ae, be


def slices(a, b, a0, a1, b0, b1):
    """Emit a resynchronized gap as whole bounded slices, not positional debris."""
    while a0 < a1 or b0 < b1:
        ae, be = min(a1, a0+SLICE), min(b1, b0+SLICE)
        yield {"operation": "insert" if a0 == ae else "delete" if b0 == be else "replace",
            "a_start": a0, "a_end": ae, "b_start": b0, "b_end": be,
            "a_text": a.peek(a0, ae-a0), "b_text": b.peek(b0, be-b0)}
        a0, b0 = ae, be


def line_fingerprints(reader, start, end):
    """Fingerprint short lines (with their offsets) for resynchronization.

    Lines longer than LONG_LINE are skipped: they hold no stable boundary for
    realignment and inline alignment handles them instead. Collection stays
    bounded by RESYNC_BYTES and RESYNC_LINES.
    """
    offsets, prints, position = [], [], start
    limit = min(end, start+RESYNC_BYTES)
    while position < limit and len(prints) < RESYNC_LINES:
        block = reader.peek(position, LONG_LINE)
        if not block:
            break
        cut = block.find("\n")
        if cut < 0:
            if position+len(block) >= limit:
                break
            position += len(block)  # inside a huge line; resume after this chunk
            continue
        offsets.append(position)
        prints.append(hash(block[:cut+1]))
        position += cut+1
    return offsets, prints


def resync(a, b, a0, a1, b0, b1):
    """Locate the next shared line after a gap too large for one window."""
    offsets_a, prints_a = line_fingerprints(a, a0, a1)
    offsets_b, prints_b = line_fingerprints(b, b0, b1)
    if not prints_a or not prints_b:
        return None
    for op, i, j, k, l in SequenceMatcher(None, prints_a, prints_b, autojunk=True).get_opcodes():
        if op == "equal":
            return offsets_a[i], offsets_b[k]
    return None


def inline_aligned(a, b, a0, a1, b0, b1, depth=0):
    """Divide a huge-line region by relocating a midpoint anchor substring.

    Windows share no line here, so positional comparison would call the whole
    region replaced. Relocating one anchor at a time keeps local edits local.
    """
    if depth >= DEPTH or max(a1-a0, b1-b0) <= LONG_LINE or max(a1-a0, b1-b0) > INLINE_LIMIT:
        yield from fragments(a, b, a0, a1, b0, b1)
        return
    anchor = a0 + (a1-a0)//2
    # A recursive region may end before the underlying text. Borrowing its
    # suffix makes the next region start beyond a1 (261104 independent review).
    needle = a.peek(anchor, min(ANCHOR, a1-anchor))
    position, found = b0, None
    while position < b1 and len(needle) == ANCHOR:
        size = min(SCAN+ANCHOR, b1-position)
        if size < ANCHOR:
            break
        hit = b.peek(position, size).find(needle)
        if hit >= 0 and hit+ANCHOR <= size:
            found = position+hit
            break
        position += SCAN
    if found is None:
        yield from fragments(a, b, a0, a1, b0, b1)
        return
    yield from inline_aligned(a, b, a0, anchor, b0, found, depth+1)
    yield from inline_aligned(a, b, anchor+ANCHOR, a1, found+ANCHOR, b1, depth+1)


def aligned(a, b):
    a0, a1, b0, b1 = trimmed(a, b, 0, a.length, 0, b.length)
    while a0 < a1 or b0 < b1:
        if a0 == a1 or b0 == b1:
            yield from fragments(a, b, a0, a1, b0, b1)
            return
        first, second = a.peek(a0, min(WINDOW, a1-a0)), b.peek(b0, min(WINDOW, b1-b0))
        lines_a, lines_b = first.splitlines(keepends=True), second.splitlines(keepends=True)
        offsets_a, offsets_b = list(accumulate(map(len, lines_a), initial=0)), list(accumulate(map(len, lines_b), initial=0))
        # Preserve shifted matching lines; never compare windows solely by position.
        operations = SequenceMatcher(None, lines_a, lines_b, autojunk=True).get_opcodes()
        if not any(op == "equal" for op, *_ in operations):
            # No shared line in this window: an insert/delete larger than one
            # window (or a huge single line) has desynchronized the sides. Fall
            # back to positional fragments only when nothing realigns them.
            sync = resync(a, b, a0, a1, b0, b1)
            if sync and (sync[0] > a0 or sync[1] > b0):
                yield from slices(a, b, a0, sync[0], b0, sync[1])
                a0, b0 = sync
                continue
            yield from inline_aligned(a, b, a0, a1, b0, b1)
            return
        stop_a, stop_b = len(lines_a), len(lines_b)
        if a0+len(first) < a1 or b0+len(second) < b1:
            anchors = [(j,l) for op,i,j,k,l in operations if op == "equal" and j and l]
            if anchors:
                stop_a, stop_b = anchors[-1]
        for op, i, j, k, l in operations:
            if i >= stop_a and k >= stop_b:
                break
            if op != "equal":
                yield from fragments(a, b, a0+offsets_a[i], a0+offsets_a[j], b0+offsets_b[k], b0+offsets_b[l])
        a0 += offsets_a[stop_a]; b0 += offsets_b[stop_b]
