"""User labels survive restart and preserve snapshot, CAS and import semantics."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import ExchangeKey, encode_step_id
from ccwa.store.artifacts import ArtifactStore, ARTIFACT_SCHEMA
from ccwa.store.db import opened
from ccwa.store.prompt_snapshots import PromptSnapshots

THREAD = "thread_" + "a"*32
OTHER_THREAD = "thread_" + "b"*32
SOURCE = str(UUID(int=1))
STEP = encode_step_id(ExchangeKey(UUID(int=1), UUID(int=2)))


@pytest.fixture
def store(tmp_path):
    return ArtifactStore(tmp_path, clock_us=lambda: 1234567).start()


def save(store, **kwargs):
    return store.save_thread_annotation(THREAD, SOURCE, expected_revision=0, **kwargs)


def test_default_and_restart_preserve_user_labels(store):
    assert store.get_thread_annotation(THREAD) == {"thread_id": THREAD, "source_id": None,
        "title": "", "tags": [], "note": "", "revision": 0, "updated_at": None}
    first = save(store, title="干净子代理试验", tags=["trial", "agent"], note="检查工具反馈")
    assert first == {"thread_id": THREAD, "source_id": SOURCE, "title": "干净子代理试验",
        "tags": ["agent", "trial"], "note": "检查工具反馈", "revision": 1, "updated_at": 1234567}
    restarted = ArtifactStore(store.root).start()
    assert restarted.get_thread_annotation(THREAD) == first


def test_partial_updates_and_shared_annotation_revision_freeze_values(store):
    empty_revision = store.annotation_revision
    first = save(store, title="first", tags=["trial"], note="keep")
    first_revision = store.annotation_revision
    store.save_annotation(STEP, expected_revision=0, star=True, note="step annotation")
    middle_revision = store.annotation_revision
    second = store.save_thread_annotation(THREAD, SOURCE, expected_revision=1, title="second")
    assert second["revision"] == 2 and second["tags"] == ["trial"] and second["note"] == "keep"
    assert store.annotation_revision == middle_revision+1
    assert store.get_thread_annotation(THREAD, as_of_revision=empty_revision)["revision"] == 0
    assert store.get_thread_annotation(THREAD, as_of_revision=first_revision) == first
    assert store.get_thread_annotation(THREAD, as_of_revision=middle_revision) == first
    assert store.get_annotation(STEP)["note"] == "step annotation"
    cleared = store.save_thread_annotation(THREAD, SOURCE, expected_revision=2, title="", tags=[], note="")
    assert cleared["title"] == cleared["note"] == "" and cleared["tags"] == []


def test_conflicting_revision_or_source_does_not_change_metadata(store):
    original = save(store, title="first")
    revision = store.annotation_revision
    for source, expected in ((SOURCE, 0), (SOURCE, True), (SOURCE, -1), (str(UUID(int=9)), 1)):
        with pytest.raises(AppError) as exc:
            store.save_thread_annotation(THREAD, source, expected_revision=expected, title="changed")
        assert exc.value.code == "revision_conflict"
    assert store.get_thread_annotation(THREAD) == original
    assert store.annotation_revision == revision


def test_simultaneous_compare_and_swap_allows_one_writer(store):
    def update(title):
        try:
            return save(store, title=title)["revision"]
        except AppError as exc:
            return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, ["first", "second"]))
    assert sorted(str(value) for value in results) == ["1", "revision_conflict"]
    assert store.annotation_revision == 1


@pytest.mark.parametrize("target", ["", "thread_a", "thread_"+"A"*32, "thread_"+"g"*32,
                                     "../thread_"+"a"*32, None, 1])
def test_thread_id_is_validated_on_read_and_write(store, target):
    with pytest.raises(AppError) as exc:
        store.get_thread_annotation(target)
    assert exc.value.code == "bad_parameter"
    with pytest.raises(AppError):
        store.save_thread_annotation(target, SOURCE, expected_revision=0, title="bad")
    assert store.annotation_revision == 0


@pytest.mark.parametrize("values", [
    {"title": "x"*257}, {"title": 1}, {"title": "\ud800"}, {"note": "x"*65537}, {"note": False},
    {"tags": "trial"}, {"tags": ["x"]*2}, {"tags": [""]}, {"tags": ["  "]},
    {"tags": [1]}, {"tags": ["x"*65]}, {"tags": [str(n) for n in range(33)]}, {"tags": ["\udfff"]},
])
def test_invalid_metadata_does_not_advance_revision(store, values):
    with pytest.raises(AppError) as exc:
        save(store, **values)
    assert exc.value.code == "bad_parameter"
    assert store.annotation_revision == 0


def test_length_boundaries_and_source_validation(store):
    value = save(store, title="名"*256, note="n"*65536, tags=[str(n).ljust(64, "x") for n in range(32)])
    assert len(value["tags"]) == 32 and len(value["note"]) == 65536
    for source in (None, "../unsafe", "not-a-uuid"):
        with pytest.raises(AppError) as exc:
            store.save_thread_annotation(OTHER_THREAD, source, expected_revision=0)
        assert exc.value.code == "bad_parameter"
    for revision in (-1, True, "1"):
        with pytest.raises(AppError):
            store.get_thread_annotation(THREAD, as_of_revision=revision)


def test_reservation_commits_with_metadata_and_replays_after_restart(store):
    key, body = str(uuid4()), {"expected_revision": 0, "title": "one"}
    reservation = store.idem_begin("shared", "threads.annotate", key, body)
    value = save(store, title="one", reservation=reservation)
    restarted = ArtifactStore(store.root, clock_us=store.clock_us).start()
    replay = restarted.idem_begin("shared", "threads.annotate", key, body)
    assert replay.state == "replay"
    assert replay.response == {"status": 200, "data": value}
    assert restarted.get_thread_annotation(THREAD) == value


def test_reservation_failure_rolls_back_metadata_and_global_revision(store):
    reservation = store.idem_begin("shared", "threads.annotate", str(uuid4()), {})
    forged = replace(reservation, owner_token="incorrect")
    with pytest.raises(AppError) as exc:
        save(store, title="must rollback", reservation=forged)
    assert exc.value.code == "idempotency_conflict"
    assert store.get_thread_annotation(THREAD)["revision"] == store.annotation_revision == 0
    assert store.idem_begin("shared", "threads.annotate", reservation.key, {}).state == "in_progress"


def test_export_import_same_values_are_idempotent_and_local_history_is_independent(store, tmp_path):
    save(store, title="first", tags=["tag"], note="note")
    value = store.save_thread_annotation(THREAD, SOURCE, expected_revision=1, title="latest")
    exported = store.export_thread_annotations([THREAD, OTHER_THREAD, THREAD])
    assert exported == [value]
    target = ArtifactStore(tmp_path / "import", clock_us=lambda: 9876543).start()
    target.import_thread_annotations(exported)
    imported = target.get_thread_annotation(THREAD)
    assert {key: imported[key] for key in ("thread_id", "source_id", "title", "tags", "note")} == {
        key: value[key] for key in ("thread_id", "source_id", "title", "tags", "note")}
    assert imported["revision"] == 1 and imported["updated_at"] == 9876543
    revision = target.annotation_revision
    target.import_thread_annotations(exported)
    assert target.annotation_revision == revision
    assert target.get_thread_annotation(THREAD) == imported


def test_import_conflict_rolls_back_earlier_rows_and_preserves_local_value(store):
    local = save(store, title="local")
    revision = store.annotation_revision
    other = local | {"thread_id": OTHER_THREAD, "title": "new"}
    with pytest.raises(AppError) as exc:
        store.import_thread_annotations([other, local | {"title": "foreign"}])
    assert exc.value.code == "revision_conflict"
    assert store.get_thread_annotation(THREAD) == local
    assert store.get_thread_annotation(OTHER_THREAD)["revision"] == 0
    assert store.annotation_revision == revision


@pytest.mark.parametrize("patch", [{"source_id": None}, {"revision": 0}, {"updated_at": "now"},
                                  {"tags": ["same", "same"]}, {"unexpected": "field"}])
def test_import_validates_external_rows_transactionally(store, patch):
    value = {"thread_id": THREAD, "source_id": SOURCE, "title": "import", "tags": [], "note": "",
             "revision": 1, "updated_at": 5}
    with pytest.raises(AppError) as exc:
        store.import_thread_annotations([value | {"thread_id": OTHER_THREAD}, value | patch])
    assert exc.value.code == "bad_parameter"
    assert store.annotation_revision == 0
    assert store.get_thread_annotation(OTHER_THREAD)["revision"] == 0


def test_existing_artifact_database_is_extended_without_losing_annotations(tmp_path):
    store = ArtifactStore(tmp_path)
    with opened(store.path) as connection:
        connection.executescript(ARTIFACT_SCHEMA)
    existing = store.save_annotation(STEP, expected_revision=0, note="old data", star=True)
    PromptSnapshots(store).start()
    store.start()
    assert store.get_annotation(STEP) == existing
    save(store, title="new thread metadata")
    restarted = ArtifactStore(tmp_path).start()
    assert restarted.get_annotation(STEP) == existing
    assert restarted.get_thread_annotation(THREAD)["title"] == "new thread metadata"
    with opened(store.path, readonly=True) as connection:
        assert connection.execute("SELECT version FROM artifact_extensions WHERE name='prompt_snapshots'").fetchone()[0] == 1


def test_unknown_extension_version_is_rejected_without_overwriting_metadata(store):
    value = save(store, title="keep")
    with opened(store.path) as connection:
        connection.execute("UPDATE artifact_extensions SET version=2 WHERE name='thread_annotations'")
        connection.commit()
    with pytest.raises(AppError) as exc:
        ArtifactStore(store.root).start()
    assert exc.value.code == "source_unavailable"
    assert store.get_thread_annotation(THREAD) == value
