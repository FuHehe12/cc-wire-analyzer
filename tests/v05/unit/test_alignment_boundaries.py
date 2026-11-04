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
