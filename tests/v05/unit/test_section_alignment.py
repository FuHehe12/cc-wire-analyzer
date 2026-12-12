"""Repeated sections, offsets in the original text, and cancellation."""
from hashlib import sha256
import random
from types import SimpleNamespace

import pytest

from ccwa.analysis.alignment import section_gaps
from ccwa.query import analysis_compare


def metadata(parts):
    offset = 0
    for part in parts:
        yield {"kind": "text", "field": "text", "role": "user", "digest": sha256(part.encode()).hexdigest(),
               "start_char": offset, "end_char": offset+len(part), "length": len(part)}
        offset += len(part)


def changes(patch, first, second):
    parts = {"a": first, "b": second}
    texts = {side: "".join(items) for side, items in parts.items()}
    patch.setattr(analysis_compare, "sections", lambda _, key, side: metadata(parts[side]))
    run = {"id": "fixture", "state": {"inputs": {side: {"length": len(text)} for side, text in texts.items()}}}
    cache = SimpleNamespace(texts=lambda _, side, offset, length: texts[side][offset:offset+length])
    limits = set()
    result = list(analysis_compare.section_changes(SimpleNamespace(cache=cache), run, lambda: None, limits))
    a, b = texts.values()
    left = right = 0
    actual = []
    for row in result:
        i, j = row["a_start"], row["a_end"]
        k, stop = row["b_start"], row["b_end"]
        assert left <= i <= j <= len(a) and right <= k <= stop <= len(b)
        assert a[left:i] == b[right:k]
        assert a[i:j] == row["a_text"] and b[k:stop] == row["b_text"]
        actual.extend([a[left:i], row["b_text"]])
        left, right = j, stop
    assert "".join(actual)+a[left:] == b
    return result, limits


def test_alternating_sections_keep_middle_insert_local(monkeypatch):
    parts = ["abc", "汉😀"] * 1500
    result, limits = changes(monkeypatch, parts, parts[:1500]+["added"]+parts[1500:])
    assert not limits and len(result) == 1
    assert result[0]["a_start"] == 3750 and result[0]["b_text"] == "added"


def test_repeated_interior_uses_bounded_candidates_and_exposes_limit(monkeypatch):
    shared = ["A", "B"]*1500
    result, limits = changes(monkeypatch, ["x"]+shared+["y"], ["s"]*31+shared+["t"])
    assert limits == {"section_repetition"}
    assert sum(len(row["a_text"])+len(row["b_text"]) for row in result) == 34


def test_repeated_and_random_sections_reconstruct_both_sides(monkeypatch):
    rng = random.Random(261212)
    alphabet = ["a", "b", "", "汉", "😀", "a\n", "\r\n", "xyz"]
    for _ in range(80):
        a = rng.choices(alphabet, k=rng.randrange(0, 300))
        b = a.copy()
        for _ in range(5):
            start = rng.randrange(len(b)+1)
            b[start:start+rng.randrange(24)] = rng.choices(alphabet, k=rng.randrange(24))
        changes(monkeypatch, a, b)
        changes(monkeypatch, b, a)


def test_long_section_scan_can_be_cancelled_before_first_change():
    calls = []
    def check():
        calls.append(True)
        if len(calls) == 5:
            raise InterruptedError
    with pytest.raises(InterruptedError):
        list(section_gaps("x"+"ab"*2000+"y", "s"+"ab"*2000+"t", check, set()))


def test_normalization_skips_identical_digests_and_still_compares_variables(monkeypatch):
    parts = {"a": ["unchanged", "2026-05-29"], "b": ["unchanged", "2026-05-30"]}
    monkeypatch.setattr(analysis_compare, "sections", lambda _, key, side: metadata(parts[side]))
    def read(_, side, offset, length):
        assert offset >= len("unchanged")
        return "".join(parts[side])[offset:offset+length]
    service = SimpleNamespace(cache=SimpleNamespace(texts=read))
    assert analysis_compare.normalized_equal(service, {"id": "fixture"}, {}, lambda: None, True) == (True, True)
