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
    assert len(value["changes"]) <= 11


def test_distant_insertions_do_not_shift_later_alignment_windows():
    a = "".join(f"Distinct line {i}: preserve original content.\n" for i in range(5000))
    b = a[:31]+"FIRST"+a[31:180000]+"SECOND"+a[180000:]
    result = compare(a,b,normalize_variables=False)
    assert all(c["operation"] == "insert" for c in result["changes"])
    assert sum(len(c["b_text"]) for c in result["changes"]) == 11
