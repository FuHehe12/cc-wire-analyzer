# feature_ids: TOOL-03, APP-04
"""Old completed/partial comparisons cannot bypass the current algorithm."""
import pytest

from ccwa.analysis.alignment import ALGORITHM
from ccwa.analysis.compare import NORMALIZATION_VERSION
from ccwa.core.errors import AppError
from ccwa.query.analysis_service import Trial
from ccwa.query.filtering import coverage
from ccwa.store.analysis_cache import AnalysisCache
from test_analysis_queries import analysis, checked, cursor, pages, request as synthetic_request, RANGE
from test_timeline_store import system, record, publish


@pytest.fixture(params=[None, "section_line_aligned_v3", "section_line_aligned_v4", "section_line_aligned_v5",
                        "section_line_aligned_v6", "section_line_aligned_v7", "section_line_aligned_v8"],
                ids=["unversioned", "old_version", "v4", "v5", "v6", "v7", "v8"])
def legacy_run(system, analysis, request):
    a, b = "A" + "x" * 1000, "B" + "z" * 9000 + "A" + "x" * 511 + "y" + "x" * 1000
    first = record(system, request=synthetic_request(system=a))
    second = record(system, request=synthetic_request(system=b))
    publish(system)
    args = RANGE | {"a": first.step_id, "b": second.step_id, "part": "system", "limit": 1, "max_bytes": 6000}
    context, scope, page, options, path, _ = analysis.context("compare.get", args)
    identity = {"operation": "compare.get", "options": options, "path": path, "snapshot_id": context["snapshot_id"]}
    if request.param is not None:
        identity["comparison_algorithm"] = request.param
    state = {"before": None, "coverage": coverage([]), "comparison_algorithm": "section_line_aligned_v3",
        "summary": {"a_ref": first.step_id, "b_ref": second.step_id, "part": "system",
            "raw_equal": False, "normalized_equal": False, "normalization_version": NORMALIZATION_VERSION,
            "algorithm": "section_line_aligned_v3", "offset_basis": "concatenated_selected_sections",
            "sections": {"a": 1, "b": 1}}}
    run_id = analysis.cache.create(identity, state, context["expires_at"])
    # Synthetic representation of a completed v3 result with the known inverted range.
    with analysis.cache.batch(run_id) as batch:
        batch.put("items", "change/00000000000000000000", {"kind": "change", "operation": "replace",
            "a_start": 513, "a_end": 1, "b_start": 0, "b_end": 1, "a_text": "", "b_text": "B"})
        batch.save(state, done=True)
    return run_id, context, scope, page, options, path, a, b


def test_completed_legacy_cache_is_recomputed_and_current_result_is_reused(system, analysis, legacy_run):
    old_id, context, _, _, options, _, a, b = legacy_run
    original = analysis.cache.get(old_id)
    analysis.cache = AnalysisCache(system[1]).start()  # Reopen the actual persisted cache.
    args = options | {"snapshot_id": context["snapshot_id"], "limit": 1, "max_bytes": 6000}
    first = checked(analysis, "compare.get", args)
    assert first["data"]["algorithm"] == ALGORITHM
    all_pages = list(pages(analysis, "compare.get", first))
    previous_a = previous_b = 0
    rebuilt = []
    for page in all_pages:
        assert page["data"]["algorithm"] == ALGORITHM
        assert page["snapshot_id"] == context["snapshot_id"]
        for row in page["data"]["changes"]:
            a0, a1, b0, b1 = (row[key] for key in ("a_start", "a_end", "b_start", "b_end"))
            assert previous_a <= a0 <= a1 <= len(a)
            assert previous_b <= b0 <= b1 <= len(b)
            assert a[previous_a:a0] == b[previous_b:b0]
            assert row["a_text"] == a[a0:a1] and row["b_text"] == b[b0:b1]
            rebuilt.extend((a[previous_a:a0], row["b_text"]))
            previous_a, previous_b = a1, b1
    rebuilt.append(a[previous_a:])
    assert "".join(rebuilt) == b
    link = first["data"]["section_links"]["a"]
    current_id = analysis.cursors.decode(cursor(link), "compare.get")["p"]["run_id"]
    assert current_id != old_id
    again = checked(analysis, "compare.get", args)
    assert analysis.cursors.decode(cursor(again["data"]["section_links"]["a"]), "compare.get")["p"]["run_id"] == current_id
    assert analysis.cache.get(old_id) == original  # Never rewrite an existing frozen result.


@pytest.mark.parametrize("series", ["items", "sections_a"])
def test_old_result_and_section_cursors_expire_without_mixing_versions(analysis, legacy_run, series):
    run_id, context, scope, page, options, path, *_ = legacy_run
    original = analysis.cache.get(run_id)
    link = analysis.link("compare.get", context, scope, page, options, path,
        {"run_id": run_id, "series": series, "after": ""})
    with pytest.raises(AppError) as failure:
        analysis.read("compare.get", {"cursor": cursor(link)})
    assert failure.value.code == "cursor_expired"
    assert failure.value.details["reason"] == "comparison_algorithm_changed"
    assert analysis.cache.get(run_id) == original


def test_old_unfinished_job_is_not_resumed_into_its_existing_run(analysis, legacy_run):
    run_id, context, *_ = legacy_run
    run = analysis.cache.get(run_id)
    with analysis.cache.batch(run_id) as batch:
        batch.save(run["state"], done=False)
    original = analysis.cache.get(run_id)
    args = {"run_id": run_id, "snapshot_id": context["snapshot_id"]}
    assert not analysis.valid({"input_snapshot": {"snapshot_id": context["snapshot_id"]}, "args_safe": args})
    with pytest.raises(AppError) as failure:
        analysis.run(Trial(), args)
    assert failure.value.code == "cursor_expired"
    assert analysis.cache.get(run_id) == original


def test_comparison_reads_both_sides_on_its_own_writer(analysis, legacy_run, monkeypatch):
    import ccwa.store.analysis_cache as storage

    _, context, _, _, options, *_ = legacy_run
    original = storage.opened
    opens = []
    project = analysis.reads.project
    projections = []

    def trace_input(record, *args, **kwargs):
        projections.append(record["step_id"])
        return project(record, *args, **kwargs)

    def track(path, **kwargs):
        if path != analysis.cache.path:
            opens.append(kwargs.get("readonly", False))
        return original(path, **kwargs)

    monkeypatch.setattr(storage, "opened", track)
    monkeypatch.setattr(analysis.reads, "project", trace_input)
    result = checked(analysis, "compare.get", options | {"snapshot_id": context["snapshot_id"]})
    assert "job" not in result["data"], result["coverage"]
    assert result["data"]["algorithm"] == ALGORITHM
    assert result["data"]["changes"] and not result["data"]["raw_equal"]
    assert result["snapshot_id"] == context["snapshot_id"]
    # Admission, execution and the first page have fixed costs independent of
    # the number of text windows and the number of passes over the sections.
    assert opens.count(False) == 2
    assert opens.count(True) <= 7
    assert projections == [options["a"], options["b"]]
