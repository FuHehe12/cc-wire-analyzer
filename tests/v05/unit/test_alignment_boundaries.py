# feature_ids: TOOL-03
"""Diff ranges must describe the original texts even with repeated anchors."""
import random

import pytest

from ccwa.analysis.compare import compare


def assert_exact(a, b):
    result = compare(a, b, normalize_variables=False)
    previous_a = previous_b = 0
    rebuilt = []
    for row in result['changes']:
        a0, a1, b0, b1 = (row[key] for key in ('a_start', 'a_end', 'b_start', 'b_end'))
        assert previous_a <= a0 <= a1 <= len(a)
        assert previous_b <= b0 <= b1 <= len(b)
        assert a[previous_a:a0] == b[previous_b:b0]
        assert row['a_text'] == a[a0:a1]
        assert row['b_text'] == b[b0:b1]
        rebuilt.extend((a[previous_a:a0], row['b_text']))
        previous_a, previous_b = a1, b1
    assert a[previous_a:] == b[previous_b:]
    rebuilt.append(a[previous_a:])
    assert ''.join(rebuilt) == b
    return result


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('suffix', ['x' * 1000, '\u4e2d' * 1000], ids=['ascii', 'unicode'])
def test_anchor_cannot_escape_trimmed_source_region(reverse, suffix):
    a = 'A' + suffix
    b = 'B' + 'z' * 9000 + 'A' + suffix[:511] + 'y' + suffix
    assert_exact(*( (b, a) if reverse else (a, b) ))


def test_periodic_long_lines_preserve_both_original_coordinate_spaces():
    rng = random.Random(261104)
    for _ in range(80):
        token = rng.choice(['xy', 'abc', '\u4e2d\u6587', '"type":"string",'])
        a = token * rng.randrange(500, 5000)
        b = a
        for _ in range(3):
            start = rng.randrange(len(b) + 1)
            end = min(len(b), start + rng.randrange(1500))
            b = b[:start] + rng.choice(['Q', token * rng.randrange(700), '']) + b[end:]
        assert_exact(a, b)
        assert_exact(b, a)


@pytest.mark.parametrize("reverse", [False, True])
def test_sparse_matching_lines_do_not_hide_a_longer_contiguous_run(reverse):
    kept = "".join(f"shared-{i:06d} " + "x"*35 + "\n" for i in range(2300))
    removed = "".join((f"shared-{i:06d} " + "x"*35 if i % 62 == 0 and i < 16*62
                       else f"delete-{i:06d} " + "y"*35) + "\n" for i in range(2120))
    pair = removed + kept + "old!", kept + "new!"
    result = assert_exact(*(pair[::-1] if reverse else pair))
    assert result["alignment_limits"] == []
    assert sum(len(c["a_text"])+len(c["b_text"]) for c in result["changes"]) == len(removed)+6


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("line", ["重复结构|"*6+"\n", "{i:06d}"+"t"*29], ids=["periodic", "single-line"])
def test_sparse_matches_around_repeated_or_unsplit_history(reverse, line):
    kept = "".join(line.format(i=i) for i in range(2300))
    removed = "".join(line.format(i=i) if i % 62 == 0 and i < 16*62
        else f"delete-{i:06d} " + "y"*35 + "\n" for i in range(2120))
    pair = removed + kept + "old!", kept + "replace!"
    result = assert_exact(*(pair[::-1] if reverse else pair))
    assert result["alignment_limits"] == []
    assert sum(len(c["a_text"])+len(c["b_text"]) for c in result["changes"]) == len(removed)+10


def test_random_multiline_and_long_json_reconstruction():
    import json
    rng = random.Random(261212)
    for i in range(160):
        if i % 8:
            body = "".join(rng.choices(["a\n", "x\r\n", "中文", "😀\n", "\n", "bar"]*2, k=rng.randrange(1, 400)))
        else:
            body = json.dumps([{"id": j, "description": "test"*9} for j in range(3000)])
        other = body
        for _ in range(6):
            cut = rng.randrange(len(other)+1)
            other = other[:cut]+rng.choice(["", "a\n"*40, "B", "🙂"])+other[cut+rng.randrange(500):]
        assert_exact(body, other)
        assert_exact(other, body)


@pytest.mark.parametrize("left,expected", [
    ("x\n"*33000, {"line_count"}),
    ("中"*710000, {"line_bytes"}),
    ("文"*1400000, {"line_bytes", "inline_bytes"}),
], ids=["count", "utf8", "inline"])
def test_limits_are_visible_without_losing_any_text(left, expected):
    assert set(assert_exact(left, "other")["alignment_limits"]) == expected
