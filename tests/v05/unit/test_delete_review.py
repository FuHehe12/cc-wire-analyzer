# feature_ids: REC-08
"""Delete confirmation tracks selected days while unrelated capture continues."""
import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.store import CaptureStore, ExchangeStart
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
