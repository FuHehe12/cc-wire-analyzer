# feature_ids: TOOL-03
"""Align line boundaries with bounded text windows; emit exact original ranges."""
from bisect import bisect_left
from difflib import SequenceMatcher

ALGORITHM = "section_line_aligned_v9"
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
    return increasing_matches((offset, positions[line], len(line))
        for offset, line in lines(a, a0, a1, limits)
        if line in positions and len(positions[line]) <= MAX_MATCHES_PER_LINE)


def increasing_matches(candidates):
    """Choose a monotone chain from (left offset, ascending right offsets, size)."""
    ends, tails = [], []
    for offset, hits, size in candidates:
        # Descending matches prevent reusing the same input twice.
        for target in reversed(hits):
            index = bisect_left(ends, target)
            node = (offset, target, size, tails[index-1] if index else None)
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


def locate(a, b, a0, a1, b0, b1):
    """Probe the shorter side for large shifts so the sample avoids the deleted block."""
    shift = (b1-b0)-(a1-a0)
    if shift < -LONG_LINE:
        right, left = locate(b, a, b0, b1, a0, a1)
        return left, right
    if min(a1-a0, b1-b0) < ANCHOR:
        return None, None
    anchor = min(a0+(a1-a0)//2, a1-ANCHOR)
    needle = a.peek(anchor, ANCHOR)
    if shift > LONG_LINE:
        # Prefer either aligned end to the first distant hit in periodic text.
        nearby = []
        for target in (b0+(anchor-a0), b1-(a1-anchor)):
            start = max(b0, target-SCAN//2)
            text = b.peek(start, min(b1-start, SCAN+ANCHOR))
            offset = target-start
            for hit in (text.rfind(needle, 0, offset+ANCHOR), text.find(needle, offset)):
                if hit >= 0:
                    nearby.append((abs(offset-hit), start+hit))
        if nearby:
            return anchor, min(nearby)[1]
    position = b0
    while position+ANCHOR <= b1:
        size = min(SCAN+ANCHOR, b1-position)
        hit = b.peek(position, size).find(needle)
        if hit >= 0:
            return anchor, position+hit
        position += SCAN
    return None, None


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
    anchor, found = locate(a, b, a0, a1, b0, b1)
    if anchor is None:
        yield from fragments(a, b, a0, a1, b0, b1)
        return
    before = (a0, anchor, b0, found)
    after = (anchor+ANCHOR, a1, found+ANCHOR, b1)
    if abs((a1-a0)-(b1-b0)) > LONG_LINE:
        # Extend the relocated run before looking for anchors in the remaining gaps.
        before = trimmed(a, b, *before)
        after = trimmed(a, b, *after)
    yield from inline_aligned(a, b, *before, limits, depth+1)
    yield from inline_aligned(a, b, *after, limits, depth+1)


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


def section_gaps(a, b, check, limits):
    """Trim equal ends, then pair sections without expanding a repeated-key product."""
    start, end_a, end_b = 0, len(a), len(b)
    while start < min(end_a, end_b) and a[start] == b[start]:
        if start % 128 == 0:
            check()
        start += 1
    while start < min(end_a, end_b) and a[end_a-1] == b[end_b-1]:
        if end_a % 128 == 0:
            check()
        end_a -= 1
        end_b -= 1
    if start == end_a or start == end_b:
        if end_a != end_b:
            yield start, end_a, start, end_b
        return
    if max(end_a, end_b)-start <= 128:
        matcher = SequenceMatcher(None, a[start:end_a], b[start:end_b], autojunk=False)
        for op, i, j, k, stop in matcher.get_opcodes():
            if op != "equal":
                yield start+i, start+j, start+k, start+stop
        return

    positions = {}
    for j in range(start, end_b):
        if j % 128 == 0:
            check()
        positions.setdefault(b[j], []).append(j)

    def candidates():
        for i in range(start, end_a):
            if i % 128 == 0:
                check()
            hits = positions.get(a[i], ())
            if len(hits) > 8:
                # Keep nearby matches from both ends of a shifted periodic run.
                limits.add("section_repetition")
                near = set()
                for expected in (i, i+end_b-end_a):
                    mid = bisect_left(hits, expected)
                    near.update(hits[max(0, mid-2):mid+2])
                hits = sorted(near)
            if hits:
                yield i, hits, 1

    left = right = start
    for i, j, _ in increasing_matches(candidates()):
        if i % 128 == 0:
            check()
        if left < i or right < j:
            yield left, i, right, j
        left, right = i+1, j+1
    if left < end_a or right < end_b:
        yield left, end_a, right, end_b
