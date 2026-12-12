"""Identity corrections retain old references without silently merging labels."""
import pytest

from ccwa.core.errors import AppError
from ccwa.store import snapshots
from ccwa.store.db import opened, transaction
from ccwa.timeline.threads import stable_id
from test_thread_queries import system, wire, publish, query


def corrected(system, old, replacements):
    derived = system[2]
    with opened(system[0].catalog.path) as connection, transaction(connection):
        revision = system[0].catalog.bump(connection)
        rows = connection.execute("SELECT * FROM thread_members WHERE thread_id=? AND valid_to_catalog_revision IS NULL", (old,)).fetchall()
        connection.execute("UPDATE thread_members SET valid_to_catalog_revision=? WHERE thread_id=? AND valid_to_catalog_revision IS NULL", (revision, old))
        for row, replacement in zip(rows, replacements):
            if replacement:
                connection.execute("INSERT INTO thread_members VALUES(?,?,?,?,NULL,?,?)",
                    (replacement, row["source_id"], row["exchange_id"], revision, row["day"], row["ancestors_json"]))
    return revision


def test_history_reports_correction_at_selected_revision_and_preserves_labels(system):
    handle = wire(system)
    publish(system)
    old = query(system, "threads.resolve", {"step_id": handle.step_id})["data"]["candidates"][0]["thread_id"]
    page = query(system, "threads.get", thread=old)
    context = system[2].get_snapshot(page["snapshot_id"])
    source = page["data"]["thread"]["source_id"]
    system[1].save_thread_annotation(old, source_id=source, expected_revision=0, title="original")
    replacement = stable_id("replacement")
    revision = corrected(system, old, [replacement])
    assert system[2].thread_history(old, context)["status"] == "unchanged"
    result = system[2].thread_history(old, context | {"membership_catalog_revision": revision})
    assert result["status"] == "superseded" and result["candidate_thread_ids"] == [replacement]
    assert not result["labels_moved"]
    assert system[1].get_thread_annotation(old)["title"] == "original"
    assert system[1].get_thread_annotation(replacement)["title"] == ""


def test_history_split_and_missing_members_never_claim_unique(system):
    wire(system)
    wire(system)
    publish(system)
    page = query(system, params={"client_session_id": "parent"})
    old = page["data"]["items"][0]["thread_id"]
    context = system[2].get_snapshot(page["snapshot_id"])
    revision = corrected(system, old, [stable_id("a"), stable_id("b")])
    result = system[2].thread_history(old, context | {"membership_catalog_revision": revision})
    assert result["status"] == "ambiguous" and result["candidate_count"] == 2
    with opened(system[0].catalog.path) as connection, transaction(connection):
        connection.execute("UPDATE thread_members SET valid_to_catalog_revision=? WHERE thread_id=?", (revision+1, stable_id("b")))
    result = system[2].thread_history(old, context | {"membership_catalog_revision": revision+1})
    assert result["status"] == "partial" and result["missing_steps"] == 1


def test_repeated_thread_navigation_reuses_the_same_frozen_lease(system):
    handle = wire(system)
    publish(system)
    directory = query(system, "threads.resolve", {"step_id": handle.step_id})
    thread = directory["data"]["candidates"][0]["thread_id"]
    context = system[2].get_snapshot(directory["snapshot_id"])
    reads = system[3].reads
    narrowed = {reads.narrow_context(context, {"thread_id": thread})["snapshot_id"] for _ in range(130)}
    assert len(narrowed) == 1
    assert next(iter(narrowed)) != context["snapshot_id"]


@pytest.mark.parametrize("cause", ["evicted", "expired"])
def test_narrow_cannot_recreate_lost_parent_lease(system, monkeypatch, cause):
    handle = wire(system)
    publish(system)
    directory = query(system, "threads.resolve", {"step_id": handle.step_id})
    thread = directory["data"]["candidates"][0]["thread_id"]
    derived = system[2]
    context = derived.get_snapshot(directory["snapshot_id"])
    original = snapshots.get_snapshot
    def race(store, key):
        parent = original(store, key)
        if cause == "evicted":
            store.freeze(context["scope"], "threads.list", "timeline_stable", [], max_snapshots=1)
        else:
            monkeypatch.setattr(store, "clock_us", lambda: parent["expires_at"])
        return parent
    monkeypatch.setattr(snapshots, "get_snapshot", race)
    with pytest.raises(AppError) as error:
        system[3].reads.narrow_context(context, {"thread_id": thread})
    assert error.value.code == "cursor_expired"
