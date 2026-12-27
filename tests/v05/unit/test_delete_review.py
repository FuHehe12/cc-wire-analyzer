# feature_ids: REC-08
"""Delete confirmation tracks selected days while unrelated capture continues."""
import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.store import CaptureStore, ExchangeStart
from ccwa.store.artifacts import ArtifactStore
from ccwa.store.bundle import BundleManager

pytestmark = pytest.mark.unit


def capture(store, stamp):
    handle = store.begin(ExchangeStart("line", "POST", "/messages", "https://synthetic.invalid", started_utc_us=stamp))
    store.append(handle, "request", b'{"messages":[]}')
    store.finish(handle)
    store.flush()
    return DayRef(store.source_id, handle.day)


def test_unselected_day_capture_does_not_invalidate_delete(tmp_path):
    store = CaptureStore(tmp_path).start()
    try:
        selected = capture(store, 1780185599999999)
        manager = BundleManager(store)
        report = manager.preview_delete([selected])
        retained = capture(store, 1780185599999999+86400000000)
        assert manager.confirm_delete(report["preview_token"])["state"] == "completed"
        assert [(row["source_id"], row["day"]) for row in store.get_days()] == [(str(retained.source_id), retained.day.isoformat())]
    finally:
        store.close()


def test_selected_day_append_invalidates_delete(tmp_path):
    store = CaptureStore(tmp_path).start()
    try:
        selected = capture(store, 1780185599999999)
        manager = BundleManager(store)
        report = manager.preview_delete([selected])
        capture(store, 1780185599999999)
        with pytest.raises(AppError) as error:
            manager.confirm_delete(report["preview_token"])
        assert error.value.code == "revision_conflict"
        assert len(store.list_exchanges()) == 2
    finally:
        store.close()


def test_delete_preview_names_the_source_and_origin(tmp_path):
    store = CaptureStore(tmp_path).start()
    try:
        selected = capture(store, 1780185599999999)
        report = BundleManager(store).preview_delete([selected])
        item = report["object_ids"][0]
        assert item["source_name"] == "local"
        assert item["storage_class"] == "local"
        assert item["day"] == selected.day.isoformat()
    finally:
        store.close()


def test_delete_preview_separates_import_and_local_marks_on_same_date(tmp_path):
    stores = [CaptureStore(tmp_path / name).start() for name in ("local", "other")]
    try:
        refs, managers = [], []
        for index, store in enumerate(stores):
            artifacts = ArtifactStore(store.root).start()
            managers.append(BundleManager(store, artifacts))
            step = store.begin(ExchangeStart("line", "POST", "/", "https://synthetic.invalid",
                                             started_utc_us=1780185599999999))
            store.finish(step)
            store.flush()
            refs.append(DayRef(store.source_id, step.day))
            artifacts.save_annotation(step.step_id, expected_revision=0, star=not index, note="old")
            artifacts.save_annotation(step.step_id, expected_revision=1, note="import" if index else "")
        local, foreign = managers
        package = tmp_path / "sample.ccwa"
        foreign.export([refs[1]], package)
        local.confirm(local.preview(package)["preview_token"])
        assert local.preview_delete(refs)["annotation_impact"] == {"stars": 1, "step_notes": 1, "thread_notes": 0}
        here = local.preview_delete([refs[0]])
        assert here["annotation_impact"] == {"stars": 1, "step_notes": 0, "thread_notes": 0}
        assert local.preview_delete([refs[1]])["annotation_impact"] == {"stars": 0, "step_notes": 1, "thread_notes": 0}
        local.confirm_delete(here["preview_token"])
        assert local.artifacts.get_annotation(step.step_id)["note"] == "import"
    finally:
        for store in stores:
            store.close()
