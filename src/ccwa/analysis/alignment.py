# feature_ids: TOOL-03
"""Align line boundaries with bounded text windows; emit exact original ranges."""
from difflib import SequenceMatcher
from itertools import accumulate

ALGORITHM = "section_line_aligned_v2"
WINDOW = 65536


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
