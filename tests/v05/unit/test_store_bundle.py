"""Packages use synthetic bytes; publication and crash recovery are real filesystem operations."""
import json
from pathlib import Path
import sqlite3
from uuid import uuid4
import zipfile

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.store import CaptureStore, ExchangeStart
from ccwa.store.bundle import BundleManager
from ccwa.store.maintenance import Maintenance
from ccwa.store.artifacts import ArtifactStore


@pytest.fixture
def package(tmp_path):
    store = CaptureStore(tmp_path/"source").start()
    handle = store.begin(ExchangeStart("line", "POST", "/messages", "https://synthetic.invalid", started_utc_us=1780185599999999))
    store.append(handle, "request", b"{\"messages\":[{\"role\":\"user\",\"content\":\"test\"}]}")
    store.append(handle, "response", b"data: {\"delta\":\"synthetic\"}\n\n")
    store.finish(handle)
    store.flush()
    path = tmp_path/"capture.ccwa"
    manifest = BundleManager(store).export([DayRef(store.source_id, handle.day)], path)
    store.close()
    return path, handle, manifest


def test_bundle_roundtrip_and_duplicate(tmp_path, package):
    path, handle, manifest = package
    store = CaptureStore(tmp_path/"target").start()
    try:
        manager = BundleManager(store)
        preview = manager.preview(path)
        assert store.list_exchanges() == []
        assert preview["can_commit"]
        result = manager.confirm(preview["preview_token"])
        assert result["state"] == "completed"
        assert store.read_raw(handle.step_id, "response").bytes == b"data: {\"delta\":\"synthetic\"}\n\n"
        assert store.catalog.days()[0]["storage_class"] == "imported"
        assert manager.preview(path)["conflicts"][0]["code"] == "already_imported"
        exported = tmp_path/"again.ccwa"
        manager.export([DayRef(handle.key.source_id, handle.day)], exported)
        with zipfile.ZipFile(exported) as bundle:
            again = json.loads(bundle.read("manifest.json"))
        assert again["sources"] == manifest["sources"]
    finally:
        store.close()


@pytest.mark.parametrize("point", ["prepared", "after_move", "catalog_committed", "after_cleanup"])
def test_delete_crash_recovery(tmp_path, package, point):
    path, handle, _ = package
    store = CaptureStore(tmp_path/"target").start()
    manager = BundleManager(store)
    preview = manager.preview(path)
    manager.confirm(preview["preview_token"])
    def crash(stage, value):
        if stage == point:
            raise RuntimeError("simulated process crash")
    manager.fault_hook = crash
    with pytest.raises(RuntimeError):
        Maintenance(manager).delete([DayRef(handle.key.source_id, handle.day)], expected_catalog_revision=store.catalog.revision)
    store.close()
    restarted = CaptureStore(tmp_path/"target").start()
    try:
        assert restarted.list_exchanges() == []
        assert restarted.catalog.days() == []
        with sqlite3.connect(restarted.catalog.path) as db:
            assert db.execute("SELECT state FROM maintenance_intents WHERE operation='ui.storage.delete'").fetchone()[0] == "completed"
    finally:
        restarted.close()


@pytest.mark.parametrize("point", ["prepared", "after_move", "catalog_committed"])
def test_import_crash_recovery(tmp_path, package, point):
    path, handle, _ = package
    store = CaptureStore(tmp_path/"target").start()
    manager = BundleManager(store)
    preview = manager.preview(path)
    def crash(stage, value):
        if stage == point:
            raise RuntimeError("simulated process crash")
    manager.fault_hook = crash
    with pytest.raises(RuntimeError):
        manager.confirm(preview["preview_token"])
    store.close()
    restarted = CaptureStore(tmp_path/"target").start()
    try:
        assert restarted.read_raw(handle.step_id, "response").bytes.startswith(b"data:")
        assert len(restarted.list_exchanges()) == 1
        with sqlite3.connect(restarted.catalog.path) as db:
            assert db.execute("SELECT state FROM maintenance_intents").fetchone()[0] == "completed"
    finally:
        restarted.close()


@pytest.mark.parametrize("name", ["../escape", "C:/escape", "/absolute", "sources/x/raw.sqlite-wal", "manifest.json"])
def test_import_rejects_traversal_sidecars_and_duplicates(tmp_path, package, name):
    path, _, _ = package
    invalid = tmp_path/"malicious.ccwa"
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(invalid, "w") as target:
        for item in source.infolist():
            target.writestr(item, source.read(item))
        target.writestr(name, b"malicious")
    store = CaptureStore(tmp_path/"target").start()
    try:
        with pytest.raises(AppError):
            BundleManager(store).preview(invalid)
        assert store.list_exchanges() == []
    finally:
        store.close()


def test_delete_live_day_refused(tmp_path):
    store = CaptureStore(tmp_path).start()
    handle = store.begin(ExchangeStart("line", "GET", "/", "http://synthetic.invalid"))
    store.flush()
    try:
        with pytest.raises(AppError) as error:
            Maintenance(BundleManager(store)).delete([DayRef(store.source_id, handle.day)], expected_catalog_revision=store.catalog.revision)
        assert error.value.code == "recording_active"
    finally:
        store.close()


def test_annotations_roundtrip_and_recovered_key_response(tmp_path, package):
    path, handle, _ = package
    source = CaptureStore(tmp_path/"source").start()
    artifacts = ArtifactStore(source.root).start()
    artifacts.save_annotation(handle.step_id, expected_revision=0, star=True, note="原文提示")
    annotated = tmp_path/"annotated.ccwa"
    BundleManager(source, artifacts).export([DayRef(handle.key.source_id, handle.day)], annotated)
    source.close()
    target = CaptureStore(tmp_path/"target").start()
    target_artifacts = ArtifactStore(target.root).start()
    manager = BundleManager(target, target_artifacts)
    preview = manager.preview(annotated)
    key = str(uuid4())
    reservation = target_artifacts.idem_begin("ui", "ui.storage.import", key, {"preview_token": preview["preview_token"]})
    def crash(stage, value):
        if stage == "catalog_committed":
            raise RuntimeError("crash")
    manager.fault_hook = crash
    with pytest.raises(RuntimeError):
        manager.confirm(preview["preview_token"], reservation=reservation)
    target.close()
    restarted = CaptureStore(tmp_path/"target").start()
    try:
        resumed = ArtifactStore(restarted.root).start()
        assert resumed.get_annotation(handle.step_id)["note"] == "原文提示"
        replay = resumed.idem_begin("ui", "ui.storage.import", key, {"preview_token": preview["preview_token"]})
        assert replay.state == "replay" and replay.response["state"] == "completed"
    finally:
        restarted.close()


def test_delete_preview_is_fixed_and_single_use(tmp_path, package):
    path, handle, _ = package
    store = CaptureStore(tmp_path/"target").start()
    manager = BundleManager(store)
    try:
        manager.confirm(manager.preview(path)["preview_token"])
        report = manager.preview_delete([DayRef(handle.key.source_id, handle.day)])
        assert report["count"] == 1 and report["bytes"] > 0
        manager.confirm_delete(report["preview_token"])
        assert store.get_days() == []
        with pytest.raises(AppError) as error:
            manager.confirm_delete(report["preview_token"])
        assert error.value.code == "revision_conflict"
    finally:
        store.close()


def test_backup_checks_full_copy_with_local_cache_and_rejects_broken_links(tmp_path, monkeypatch):
    from ccwa.store import db

    source, target = tmp_path/"source.sqlite", tmp_path/"copy.sqlite"
    with db.opened(source) as raw:
        raw.executescript("""
            CREATE TABLE parent(id INTEGER PRIMARY KEY);
            CREATE TABLE child(ref REFERENCES parent(id));
            INSERT INTO parent VALUES(1);
            INSERT INTO child VALUES(1);
        """)
        original = raw.execute("PRAGMA cache_size").fetchone()[0]
    validate = db.integrity
    checks = []
    def inspect_copy(copy):
        checks.append(copy.execute("PRAGMA cache_size").fetchone()[0])
        validate(copy)
    monkeypatch.setattr(db, "integrity", inspect_copy)
    db.backup(source, target)
    with db.opened(target, readonly=True) as copy:
        assert copy.execute("SELECT ref FROM child").fetchone()[0] == 1
        assert copy.execute("PRAGMA cache_size").fetchone()[0] == original
    with db.opened(source) as raw:
        assert raw.execute("PRAGMA cache_size").fetchone()[0] == original
        raw.execute("PRAGMA foreign_keys=OFF")
        raw.execute("DELETE FROM parent")
        raw.commit()
    with pytest.raises(AppError) as error:
        db.backup(source, target)
    assert error.value.code == "integrity_failed" and error.value.details["reason"] == "foreign_key"
    assert checks == [-16384, -16384]
