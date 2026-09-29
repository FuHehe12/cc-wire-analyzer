"""Unknown values, exact identities and original Unicode positions stay visible."""
import pytest

from ccwa.analysis.compare import compare
from ccwa.analysis.errors import Errors, display_message
from ccwa.analysis.search import matches, streaming_matches, terms
from ccwa.analysis.stats import Statistics
from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.projections import part_index
from ccwa.store.search import SearchIndex
from test_query_reads import system, record, replay


def test_statistics_unknown_tokens_never_become_zero():
    stats = Statistics(("model", "usage"))
    for usage in ({}, {"input_total": 0}, {"input_total": 8, "input": 3, "output": 0}):
        stats.add({"model": None, "usage": usage})
    result = stats.result()
    assert result["totals"]["step_count"] == 3
    assert result["totals"]["usage"]["input_total"] == {"sum": 8, "known": 2, "missing": 1}
    assert result["totals"]["usage"]["reasoning"]["sum"] is None
    assert {group["values"]["usage"] for group in result["groups"]} == {"missing", "partial", "complete"}
    with pytest.raises(AppError):
        Statistics(("model", "model"))


def test_errors_exact_identity_missing_parameter_and_gateway():
    errors = Errors()
    base = {"upstream": "https://synthetic.invalid", "started_at": "2026-09-27T00:00:00Z", "session_id": None,
            "step_id": "one", "kind": "main"}
    for message in ("request-id=one 1234567890123456", "request-id=two 1234567890123456"):
        errors.add(base, "http", 429, message, {"/temperature": 1})
    errors.add(base, "http", 429, "request-id=one 1234567890123456", {})
    errors.add(base | {"upstream": "http://127.0.0.1:1234"}, "http", 429, "request-id=one 1234567890123456", {})
    rows = errors.result()
    assert len(rows) == 3
    assert rows[0]["count"] == 2
    assert rows[0]["parameter_distribution"][0]["missing"] == 1
    assert not rows[0]["parameter_distribution"][0]["common"]
    assert len({row["display_fingerprint"] for row in rows}) == 1
    assert "<hex>" in display_message("1234567890123456")


def test_comparison_only_normalizes_registered_variables():
    value = compare("date 2026-09-27 count 123456", "date 2027-10-28 count 123457")
    assert not value["raw_equal"] and not value["normalized_equal"]
    assert compare("date 2026-09-27", "date 2027-10-28")["normalized_equal"]
    assert compare("same", "same")["changes"] == []
    characters = compare("A", "А\u200b")["special_characters"]
    assert [item["code_point"] for item in characters] == ["U+0410", "U+200B"]


def test_search_casefold_original_offsets_and_cross_chunk_phrase():
    assert matches("straße", "STRASSE", "fts") == [(0, 6)]
    assert matches("straße", "STRASSE", "literal") == []
    assert terms('word "two words"', "fts") == ["word", "two words"]
    assert list(streaming_matches(["prefix a", "bc suf", "fix"], '"abc" suffix', "fts")) == [(7, 10), (11, 17)]
    assert matches("only one", "one two", "fts") == []


def test_trigram_index_never_loses_cross_chunk_or_short_terms(system):
    raw, _, derived, _, _ = system
    step = record(raw, "x"*4095+"汉😀字 straße suffix")
    replay(system)
    item = raw.get_exchange(step)
    day = DayRef(item["source_id"], item["day"])
    root = derived.get_generation(day)
    index = SearchIndex(derived)
    for query, mode in (("汉😀字", "literal"), ("STRASSE suffix", "fts"), ("字", "literal")):
        candidates = list(index.candidates(day, root, terms(query, mode), step_id=step, zones=("response",)))
        assert candidates
        result = [hit for candidate in candidates for hit in streaming_matches(lambda: index.chunks(day, root, candidate["read_ref"]), query, mode)]
        assert result


@pytest.mark.parametrize("text,query,mode", [
    ("aaaaaa", "aaa", "literal"), ("straße STRASSE straße", "STRASSE", "fts"),
    ("a😀b汉字 a😀b汉字", '"a😀b" 字', "fts"), ("ababa ababa", "aba ba", "fts"),
    ("one two", "one missing", "fts"), ("ßßß", "s ss", "fts"),
])
def test_streaming_matches_equal_exact_matcher_at_every_chunk_boundary(text, query, mode):
    for size in range(1, len(text)+1):
        chunks = [text[i:i+size] for i in range(0, len(text), size)]
        assert list(streaming_matches(chunks, query, mode)) == matches(text, query, mode)


def test_dense_search_yields_without_materializing_all_hits():
    import tracemalloc
    from itertools import islice
    text = "a"*2_000_000
    tracemalloc.start()
    try:
        hits = list(islice(streaming_matches([text], "a"), 1000))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert hits == [(n, n+1) for n in range(1000)]
    assert peak < 2_000_000


def test_positional_diff_reconstructs_long_adversarial_inputs():
    a, b = "ab"*20_000, "ba"*20_000+"😀"
    value = compare(a, b, normalize_variables=False)
    pieces, cursor = [], 0
    for change in value["changes"]:
        assert a[change["a_start"]:change["a_end"]] == change["a_text"]
        assert b[change["b_start"]:change["b_end"]] == change["b_text"]
        pieces.extend((a[cursor:change["a_start"]], change["b_text"]))
        cursor = change["a_end"]
    pieces.append(a[cursor:])
    assert "".join(pieces) == b
    # Anchored alignment fragments periodic inputs more than positional stepping;
    # bounded count and exact reconstruction are what must hold.
    assert len(value["changes"]) <= 32


def test_distant_insertions_do_not_shift_later_alignment_windows():
    a = "".join(f"Distinct line {i}: preserve original content.\n" for i in range(5000))
    b = a[:31]+"FIRST"+a[31:180000]+"SECOND"+a[180000:]
    result = compare(a,b,normalize_variables=False)
    assert all(c["operation"] == "insert" for c in result["changes"])
    assert sum(len(c["b_text"]) for c in result["changes"]) == 11


def lines(prefix, count):
    return "".join(f"{prefix} {i:04d} with stable line boundaries.\n" for i in range(count))


def reassembles(a, b, changes):
    """Changes must reconstruct b exactly from a, whatever the algorithm does."""
    pieces, cursor = [], 0
    for change in changes:
        assert a[change["a_start"]:change["a_end"]] == change["a_text"]
        assert b[change["b_start"]:change["b_end"]] == change["b_text"]
        pieces.extend((a[cursor:change["a_start"]], change["b_text"]))
        cursor = change["a_end"]
    pieces.append(a[cursor:])
    return "".join(pieces) == b


def test_large_delete_keeps_far_edit_local():
    """R2-M9: deleting ~100K plus a small tail edit must not call the whole text replaced."""
    kept = lines("Shared rule", 2400)
    removed = lines("Removed paragraph", 2200)
    cut = len(kept)//2
    a, b = kept[:cut]+removed+kept[cut:]+"tail original end\n", kept+"tail edited end\n"
    changes = compare(a, b)["changes"]
    assert reassembles(a, b, changes)
    assert len(changes) <= 3
    big = max(changes, key=lambda c: max(len(c["a_text"]), len(c["b_text"])))
    assert big["operation"] == "delete" and 90000 < len(big["a_text"]) < 120000
    assert "Removed paragraph" in big["a_text"]
    assert sum(len(c["a_text"])+len(c["b_text"]) for c in changes) < len(removed)+200


def test_large_insert_keeps_far_edit_local():
    """R2-M9: inserting ~96K plus a small tail edit must stay local changes."""
    kept = lines("Shared rule", 2400)
    added = lines("New paragraph", 2200)
    cut = len(kept)//2
    a, b = kept+"tail original end\n", kept[:cut]+added+kept[cut:]+"tail edited end\n"
    changes = compare(a, b)["changes"]
    assert reassembles(a, b, changes)
    assert len(changes) <= 3
    big = max(changes, key=lambda c: max(len(c["a_text"]), len(c["b_text"])))
    assert big["operation"] == "insert" and 90000 < len(big["b_text"]) < 120000
    assert sum(len(c["a_text"])+len(c["b_text"]) for c in changes) < len(added)+200


def test_huge_single_line_edits_stay_local():
    """R2-M9: local edits in one huge line must not replace the whole line."""
    body = "".join(f"field-{i:05d}=value;" for i in range(20000))
    a, b = body+"final=original;", "ab"+body+"final=edited;"
    changes = compare(a, b)["changes"]
    assert reassembles(a, b, changes)
    assert changes and all(max(len(c["a_text"]), len(c["b_text"])) <= 64 for c in changes)
    assert any(c["operation"] == "insert" and c["b_text"] == "ab" for c in changes)
    assert sum(len(c["a_text"])+len(c["b_text"]) for c in changes) < 128


def test_disjoint_large_texts_still_report_full_extent():
    """R2-M9: with no shared content the whole region stays reported."""
    left, right = lines("Alpha only", 3000), lines("Beta only", 3000)
    changes = compare(left, right)["changes"]
    assert reassembles(left, right, changes)
    assert changes and all(c["operation"] == "replace" for c in changes)
    # The shared line-template tail is correctly left out; everything else is reported.
    assert sum(len(c["a_text"]) for c in changes) >= len(left) - 100
    assert sum(len(c["b_text"]) for c in changes) >= len(right) - 100
