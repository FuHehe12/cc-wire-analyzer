# feature_ids: TOOL-03
"""Align line boundaries with bounded text windows; emit exact original ranges."""
from bisect import bisect_left

ALGORITHM = "section_line_aligned_v5"
MAX_MATCHES_PER_LINE = 8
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


def lines(reader, start, end, limits):
    """Bound both encoded size and line count, never anchor a partial line."""
    used = count = 0
    offset = start
    partial = ""
    skipping = False
    for chunk in reader.span(start, end):
        cut = 0
        while cut < len(chunk):
            if count == RESYNC_LINES:
                limits.add("line_count")
                return
            stop = chunk.find("\n", cut)+1
            piece = chunk[cut:stop or len(chunk)]
            offset += len(piece)
            used += len(piece.encode("utf-8"))
            if used > RESYNC_BYTES:
                limits.add("line_bytes")
                return
            if not skipping:
                partial += piece
                skipping = len(partial) > LONG_LINE
            if not stop:
                break
            if not skipping:
                yield offset-len(partial), partial
            count += 1
            partial, skipping = "", False
            cut = stop


def anchors(a, b, a0, a1, b0, b1, limits):
    """Increasing subsequence of exact line matches with bounded fan-out."""
    positions = {}
    for offset, line in lines(b, b0, b1, limits):
        hits = positions.setdefault(line, [])
        if len(hits) <= MAX_MATCHES_PER_LINE:
            hits.append(offset)
    ends, tails = [], []
    for offset, line in lines(a, a0, a1, limits):
        hits = positions.get(line, ())
        if len(hits) > MAX_MATCHES_PER_LINE:
            continue
        # Descending matches prevent reusing one source line twice.
        for target in reversed(hits):
            index = bisect_left(ends, target)
            node = (offset, target, len(line), tails[index-1] if index else None)
            if index == len(ends):
                ends.append(target)
                tails.append(node)
            else:
                ends[index], tails[index] = target, node
    matches = []
    node = tails[-1] if tails else None
    while node:
        offset, target, size, node = node
        matches.append((offset, target, size))
    return reversed(matches)


def inline_aligned(a, b, a0, a1, b0, b1, limits, depth=0):
    """Divide a huge-line region by relocating a midpoint anchor substring.

    Windows share no line here, so positional comparison would call the whole
    region replaced. Relocating one anchor at a time keeps local edits local.
    """
    if a0 == a1 or b0 == b1:
        yield from slices(a, b, a0, a1, b0, b1)
        return
    if max(a1-a0, b1-b0) > INLINE_LIMIT or any(
            sum(len(chunk.encode("utf-8")) for chunk in reader.span(start, stop)) > INLINE_LIMIT
            for reader, start, stop in ((a, a0, a1), (b, b0, b1))
            if stop-start > INLINE_LIMIT//4):
        limits.add("inline_bytes")
        yield from fragments(a, b, a0, a1, b0, b1)
        return
    if depth >= DEPTH or max(a1-a0, b1-b0) <= LONG_LINE:
        if depth >= DEPTH and max(a1-a0, b1-b0) > LONG_LINE:
            limits.add("depth")
        yield from fragments(a, b, a0, a1, b0, b1)
        return
    anchor = a0 + (a1-a0)//2
    # A recursive region may end before the underlying text. Borrowing its
    # suffix makes the next region start beyond a1.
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
    yield from inline_aligned(a, b, a0, anchor, b0, found, limits, depth+1)
    yield from inline_aligned(a, b, anchor+ANCHOR, a1, found+ANCHOR, b1, limits, depth+1)


def aligned(a, b, *, limits=None):
    limits = set() if limits is None else limits
    a0, a1, b0, b1 = trimmed(a, b, 0, a.length, 0, b.length)
    if a0 == a1 or b0 == b1:
        yield from fragments(a, b, a0, a1, b0, b1)
        return
    for left, right, size in anchors(a, b, a0, a1, b0, b1, limits):
        if left != a0 or right != b0:
            gap = trimmed(a, b, a0, left, b0, right)
            yield from inline_aligned(a, b, *gap, limits)
        a0, b0 = left+size, right+size
    gap = trimmed(a, b, a0, a1, b0, b1)
    yield from inline_aligned(a, b, *gap, limits)
