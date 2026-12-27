"""Thread labels follow selected raw facts through bundle recovery and deletion."""
import hashlib
import json
from uuid import uuid4
import zipfile

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.timeline_workers import TimelinePublisher
from ccwa.store import CaptureStore
from ccwa.store.artifacts import ArtifactStore
from ccwa.store.bundle import BundleManager
from ccwa.store.db import canonical, opened
from ccwa.store.derived import DerivedStore
from test_timeline_store import system, record, publish

DAY_US = 86_400_000_000
STAMP = 1780185599999999


@pytest.fixture
def package(system, tmp_path):
    first = record(system, session="shared", actor="child", stamp=STAMP)
    second = record(system, session="shared", actor="child", stamp=STAMP+DAY_US)
    unrelated = record(system, session="other", actor="private", stamp=STAMP+2*DAY_US)
    publish(system)
    raw, artifacts = system[:2]
    tid, = raw.catalog.thread_ids_for_steps([first.step_id])
    other, = raw.catalog.thread_ids_for_steps([unrelated.step_id])
    label = artifacts.save_thread_annotation(tid, raw.source_id, expected_revision=0,
        title="检查子代理", tags=["trial"], note="相关记录")
    artifacts.save_thread_annotation(other, raw.source_id, expected_revision=0,
        title="unrelated private label", tags=["private"], note="must not export")
    artifacts.save_annotation(first.step_id, expected_revision=0, note="step note", star=True)
    path = tmp_path / "thread.ccwa"
    manifest = BundleManager(raw, artifacts).export([DayRef(raw.source_id, first.day)], path)
    return {"path": path, "manifest": manifest, "thread": tid, "other": other,
            "first": first, "second": second, "unrelated": unrelated, "label": label}


@pytest.fixture
def target(tmp_path):
    raw = CaptureStore(tmp_path / "target").start()
    artifacts = ArtifactStore(raw.root).start()
    try:
        yield raw, artifacts, BundleManager(raw, artifacts)
    finally:
        raw.close()


def second_bundle(system, package, tmp_path):
    path = tmp_path / "second-day.ccwa"
    BundleManager(system[0], system[1]).export([DayRef(system[0].source_id, package["second"].day)], path)
    return path


def test_export_contains_only_selected_threads_and_roundtrip_preserves_identity(system, package, target, tmp_path):
    raw, artifacts, bundles = target
    with zipfile.ZipFile(package["path"]) as archive:
        rows = [json.loads(row) for row in archive.read("thread_annotations.jsonl").splitlines()]
        assert rows == [package["label"]]
        assert package["manifest"]["format_version"] == 2
        assert "thread_annotations.jsonl" in package["manifest"]["file_lengths"]
    report = bundles.preview(package["path"])
    assert report["can_commit"] and raw.list_exchanges() == []
    bundles.confirm(report["preview_token"])
    assert artifacts.get_thread_annotation(package["thread"])["title"] == "检查子代理"
    assert artifacts.get_thread_annotation(package["other"])["revision"] == 0
    assert artifacts.get_annotation(package["first"].step_id)["note"] == "step note"
    with pytest.raises(AppError) as pending:
        bundles.export([DayRef(package["first"].key.source_id, package["first"].day)], tmp_path / "too-early.ccwa")
    assert pending.value.details["reason"] == "thread_index_required_for_export"
    assert not (tmp_path / "too-early.ccwa").exists()
    derived = DerivedStore(raw.catalog, artifacts).start()
    publish((raw, artifacts, derived, None, TimelinePublisher(raw, derived)))
    assert raw.catalog.thread_ids_for_steps([package["first"].step_id]) == [package["thread"]]
    again = tmp_path / "again.ccwa"
    bundles.export([DayRef(package["first"].key.source_id, package["first"].day)], again)
    with zipfile.ZipFile(again) as archive:
        row, = [json.loads(line) for line in archive.read("thread_annotations.jsonl").splitlines()]
        assert row["thread_id"] == package["thread"] and row["title"] == "检查子代理"


def test_unannotated_export_remains_version_one(system, tmp_path):
    handle = record(system, actor="unannotated")
    publish(system)
    path = tmp_path / "version-one.ccwa"
    manifest = BundleManager(system[0], system[1]).export([DayRef(system[0].source_id, handle.day)], path)
    assert manifest["format_version"] == 1
    with zipfile.ZipFile(path) as archive:
        assert "thread_annotations.jsonl" not in archive.namelist()


def rewrite(package, path, mutate, *, resign=True):
    with zipfile.ZipFile(package) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(files["manifest.json"])
    mutate(files, manifest)
    if resign:
        manifest["file_lengths"] = {name: len(value) for name, value in files.items()
                                    if name not in {"manifest.json", "checksums.sha256"}}
        files["manifest.json"] = canonical(manifest).encode()
        files["checksums.sha256"] = "".join(f"{hashlib.sha256(value).hexdigest()}  {name}\n"
            for name, value in sorted(files.items()) if name != "checksums.sha256").encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in files.items():
            archive.writestr(name, value)


@pytest.mark.parametrize("case", ["foreign_source", "invalid_thread", "duplicate", "long_line", "missing_file",
                                  "wrong_version", "extra_member", "bad_digest", "bad_length"])
def test_invalid_thread_metadata_packages_are_rejected(package, target, tmp_path, case):
    raw, artifacts, bundles = target
    path = tmp_path / (case + ".ccwa")
    def mutate(files, manifest):
        row = json.loads(files["thread_annotations.jsonl"])
        if case == "foreign_source":
            row["source_id"] = str(uuid4())
        elif case == "invalid_thread":
            row["thread_id"] = "../../unsafe"
        elif case == "duplicate":
            files["thread_annotations.jsonl"] *= 2
            return
        elif case == "long_line":
            files["thread_annotations.jsonl"] = b"x"*300000 + b"\n"
            return
        elif case == "missing_file":
            del files["thread_annotations.jsonl"]
            return
        elif case == "wrong_version":
            manifest["format_version"] = 1
            return
        elif case == "extra_member":
            files["unrelated.jsonl"] = b"{}\n"
            return
        elif case == "bad_digest":
            files["thread_annotations.jsonl"] += b"\n"
            return
        elif case == "bad_length":
            manifest["file_lengths"]["thread_annotations.jsonl"] += 1
            files["manifest.json"] = canonical(manifest).encode()
            files["checksums.sha256"] = "".join(f"{hashlib.sha256(value).hexdigest()}  {name}\n"
                for name, value in sorted(files.items()) if name != "checksums.sha256").encode()
            return
        files["thread_annotations.jsonl"] = (canonical(row)+"\n").encode()
    rewrite(package["path"], path, mutate, resign=case not in {"bad_digest", "bad_length"})
    with pytest.raises(AppError):
        bundles.preview(path)
    assert raw.list_exchanges() == []
    assert artifacts.get_thread_annotation(package["thread"])["revision"] == 0


def test_split_bundle_label_conflict_is_visible_before_import(system, package, target, tmp_path):
    raw, artifacts, bundles = target
    bundles.confirm(bundles.preview(package["path"])["preview_token"])
    path = second_bundle(system, package, tmp_path)
    artifacts.save_thread_annotation(package["thread"], package["label"]["source_id"], expected_revision=1, title="local edit")
    report = bundles.preview(path)
    assert not report["can_commit"]
    assert {item["field"] for item in report["conflicts"]} == {"thread_annotation"}
    with pytest.raises(AppError) as exc:
        bundles.confirm(report["preview_token"])
    assert exc.value.code == "revision_conflict"
    assert len(raw.get_days()) == 1 and artifacts.get_thread_annotation(package["thread"])["title"] == "local edit"


def test_changed_labels_are_rechecked_after_preview(system, package, target, tmp_path):
    raw, artifacts, bundles = target
    bundles.confirm(bundles.preview(package["path"])["preview_token"])
    report = bundles.preview(second_bundle(system, package, tmp_path))
    assert report["can_commit"]
    artifacts.save_thread_annotation(package["thread"], package["label"]["source_id"], expected_revision=1, title="after preview")
    with pytest.raises(AppError) as exc:
        bundles.confirm(report["preview_token"])
    assert exc.value.code == "revision_conflict" and len(raw.get_days()) == 1


@pytest.mark.parametrize("point", ["prepared", "metadata_imported", "after_move", "catalog_committed"])
def test_import_recovers_metadata_and_preserves_later_user_edits(package, target, point):
    raw, artifacts, bundles = target
    report = bundles.preview(package["path"])
    def fault(stage, _value):
        if stage == point:
            raise RuntimeError("synthetic interruption")
    bundles.fault_hook = fault
    with pytest.raises(RuntimeError):
        bundles.confirm(report["preview_token"])
    if point != "prepared":
        artifacts.save_thread_annotation(package["thread"], package["label"]["source_id"], expected_revision=1, title="edited after import")
    raw.close()
    restarted = CaptureStore(raw.root).start()
    try:
        current = ArtifactStore(raw.root).start().get_thread_annotation(package["thread"])
        assert current["title"] == ("检查子代理" if point == "prepared" else "edited after import")
        assert current["revision"] == (1 if point == "prepared" else 2)
        assert restarted.read_raw(package["first"].step_id, "request").bytes
        with opened(restarted.catalog.path, readonly=True) as connection:
            assert connection.execute("SELECT state FROM maintenance_intents").fetchone()[0] == "completed"
    finally:
        restarted.close()


def test_concurrent_conflict_before_first_move_finishes_rejected_intent(package, target):
    raw, artifacts, bundles = target
    report = bundles.preview(package["path"])
    def fault(stage, _value):
        if stage == "prepared":
            artifacts.save_thread_annotation(package["thread"], package["label"]["source_id"], expected_revision=0, title="concurrent local value")
    bundles.fault_hook = fault
    with pytest.raises(AppError) as exc:
        bundles.confirm(report["preview_token"])
    assert exc.value.code == "revision_conflict"
    assert raw.list_exchanges() == [] and artifacts.get_annotation(package["first"].step_id)["revision"] == 0
    with opened(raw.catalog.path, readonly=True) as connection:
        assert connection.execute("SELECT state FROM maintenance_intents").fetchone()[0] == "failed"
    raw.close()
    restarted = CaptureStore(raw.root).start()
    restarted.close()


def test_deletion_preview_counts_current_marks_and_last_day_of_a_thread(system, package):
    raw, artifacts = system[:2]
    bundles = BundleManager(raw, artifacts)
    first, second = (DayRef(raw.source_id, package[key].day) for key in ("first", "second"))
    artifacts.save_annotation(package["second"].step_id, expected_revision=0, star=True, note="old")
    artifacts.save_annotation(package["second"].step_id, expected_revision=1, star=False, note="new")
    one = bundles.preview_delete([first, first])
    assert one["annotation_impact"] == {"stars": 1, "step_notes": 1, "thread_notes": 0}
    both = bundles.preview_delete([second, first])
    assert both["annotation_impact"] == {"stars": 1, "step_notes": 2, "thread_notes": 1}
    assert "step note" not in json.dumps(both)
    artifacts.save_thread_annotation(package["thread"], raw.source_id, expected_revision=1, note="edit")
    with pytest.raises(AppError) as error:
        bundles.confirm_delete(both["preview_token"])
    assert error.value.code == "revision_conflict"
    assert len(raw.get_days()) == 3
    artifacts.save_annotation(package["unrelated"].step_id, expected_revision=0, note="elsewhere")
    assert bundles.confirm_delete(one["preview_token"])["state"] == "completed"
    assert bundles.preview_delete([second])["annotation_impact"] == {
        "stars": 0, "step_notes": 1, "thread_notes": 1}


def test_imported_annotation_preview_marks_unpublished_threads_unknown(package, target):
    raw, artifacts, bundles = target
    bundles.confirm(bundles.preview(package["path"])["preview_token"])
    ref = DayRef(package["first"].key.source_id, package["first"].day)
    preview = bundles.preview_delete([ref])
    assert preview["annotation_impact"] == {"stars": 1, "step_notes": 1, "thread_notes": None}
    artifacts.save_annotation(package["first"].step_id, expected_revision=1, note="revised")
    with pytest.raises(AppError) as caught:
        bundles.confirm_delete(preview["preview_token"])
    assert caught.value.code == "revision_conflict"
    assert len(raw.get_days()) == 1


def test_delete_closes_only_removed_thread_members_at_catalog_revision(system, package):
    raw, artifacts = system[:2]
    bundles = BundleManager(raw, artifacts)
    day = DayRef(raw.source_id, package["first"].day)
    report = bundles.preview_delete([day])
    bundles.confirm_delete(report["preview_token"])
    assert raw.catalog.thread_ids_for_steps([package["first"].step_id]) == []
    assert raw.catalog.thread_ids_for_steps([package["second"].step_id]) == [package["thread"]]
    assert raw.catalog.thread_ids_for_steps([package["unrelated"].step_id]) == [package["other"]]
    with opened(raw.catalog.path, readonly=True) as connection:
        row = connection.execute("SELECT valid_to_catalog_revision FROM thread_members WHERE exchange_id=?",
                                 (str(package["first"].key.exchange_id),)).fetchone()
        assert row[0] == raw.catalog.revision
    assert artifacts.get_thread_annotation(package["thread"])["title"] == "检查子代理"


def test_cold_cache_retains_thread_identity_and_exported_labels(system, package, tmp_path):
    raw, artifacts, derived = system[:3]
    day = DayRef(raw.source_id, package["first"].day)
    assert derived.cache.evict(raw, day)
    assert raw.catalog.thread_ids_for_steps([package["first"].step_id]) == [package["thread"]]
    path = tmp_path / "cold.ccwa"
    manifest = BundleManager(raw, artifacts).export([day], path)
    assert manifest["format_version"] == 2
    with zipfile.ZipFile(path) as archive:
        row, = [json.loads(line) for line in archive.read("thread_annotations.jsonl").splitlines()]
        assert row["thread_id"] == package["thread"]
