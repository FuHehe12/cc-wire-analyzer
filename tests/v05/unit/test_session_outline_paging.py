"""Frozen session outlines page unresolved references as well as turns."""
from copy import deepcopy
from urllib.parse import parse_qs, urlsplit

from ccwa.core.schema import dumps
from test_timeline_store import system, record, publish, read


def test_1500_unresolved_references_share_the_frozen_outline_page_budget(system, monkeypatch):
    record(system)
    publish(system)
    sid = read(system)["data"]["items"][0]["session_id"]
    query = system[3]
    context, scope, *_ = query.context("sessions.get", {"_context": {"path": {"id": sid}}})
    source, stats = query.collect(context, scope)
    entries = []
    for n in range(1500):
        entry = deepcopy(source[0])
        entry["row"].update(step_id=f"st_{n:050d}", turn_id=None)
        entry["timeline"]["turn"] = None
        entries.append(entry)
    # Exercise the production prepare/page/cursor path with a controlled scale
    # projection; the raw-store/normalization path is covered separately.
    monkeypatch.setattr(query, "collect", lambda *args, **kwargs: (entries, stats))
    page = read(system, "sessions.get", {"snapshot_id": context["snapshot_id"], "limit": 200}, {"id": sid})
    delivered, snapshots = [], set()
    while True:
        assert len(dumps(page).encode()) <= 65536
        assert len(page["data"]["turns"])+len(page["data"]["unresolved_step_ids"]) <= 200
        assert page["data"]["session"]["coverage"]["unresolved_turn_steps"] == 1500
        snapshots.add(page["snapshot_id"])
        delivered.extend(page["data"]["unresolved_step_ids"])
        if not page["next"]["page"]:
            break
        cursor = parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]
        page = read(system, "sessions.get", {"cursor": cursor}, {"id": sid})
    assert delivered == [entry["row"]["step_id"] for entry in entries]
    assert len(snapshots) == 1


def test_outline_pages_do_not_repeat_unresolved_steps_on_each_turn_page(system, monkeypatch):
    record(system)
    publish(system)
    sid = read(system)["data"]["items"][0]["session_id"]
    query = system[3]
    context, scope, *_ = query.context("sessions.get", {"_context": {"path": {"id": sid}}})
    entries, stats = query.collect(context, scope)
    orphan = deepcopy(entries[0])
    orphan["row"].update(step_id="orphan", turn_id=None)
    orphan["timeline"]["turn"] = None
    monkeypatch.setattr(query, "collect", lambda *args, **kwargs: (entries+[orphan], stats))
    first = read(system, "sessions.get", {"snapshot_id": context["snapshot_id"], "limit": 1}, {"id": sid})
    assert len(first["data"]["turns"]) == 1 and first["data"]["unresolved_step_ids"] == []
    cursor = parse_qs(urlsplit(first["next"]["page"]).query)["cursor"][0]
    last = read(system, "sessions.get", {"cursor": cursor}, {"id": sid})
    assert last["data"]["turns"] == [] and last["data"]["unresolved_step_ids"] == ["orphan"]
    assert last["next"]["page"] is None
