"""Selecting a late turn filters before graph paging; cursors freeze the turn."""
from urllib.parse import parse_qs, urlsplit
import pytest

from ccwa.core.errors import AppError
from test_timeline_store import system, record, publish, read


def token(page):
    return parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]


def test_late_turn_graph_keeps_external_edges_and_frozen_cursor(system, monkeypatch):
    first = record(system, request={"model":"synthetic","max_tokens":20,"messages":[{"role":"user","content":"first input"}]})
    second = record(system, stamp=1780185600000001, request={"model":"synthetic","max_tokens":20,
        "messages":[{"role":"user","content":"second input"}]})
    publish(system)
    session = read(system)["data"]["items"][0]["session_id"]
    directory = read(system)
    summary = system[3].reads.read("steps.list", {"session":session})
    second_turn = next(r["turn_id"] for r in summary["data"]["items"] if r["step_id"] == second.step_id)
    page = read(system, "sessions.timeline", {"session":session,"turn_id":second_turn,"snapshot_id":directory["snapshot_id"]}, {"id":session})
    assert page["data"]["coverage"]["total_steps"] == 1
    assert [node["step_id"] for node in page["data"]["nodes"]] == [second.step_id]
    assert any(ref["object_ref"]["id"] == first.step_id for ref in page["data"]["external_refs"])
    # Repeat the recorded latest-turn row on both sides of a real 100-row scan
    # boundary; intervening rows are a different turn. No producer inference is
    # used to define which records the filter must select.
    service = system[3]
    from ccwa.store.read_session import read_records
    context = system[2].get_snapshot(summary["snapshot_id"])
    rows = read_records(system[0], context, limit=100)
    earlier = next(row for row in rows if row["step_id"] == first.step_id)
    later = next(row for row in rows if row["step_id"] == second.step_id)
    synthetic = [later | {"ingest_seq":202}, *[earlier | {"ingest_seq":n} for n in range(201,2,-1)], later | {"ingest_seq":2}]
    def records(raw, ctx, limit=100, before_ingest_seq=None):
        return [r for r in synthetic if before_ingest_seq is None or r["ingest_seq"] < before_ingest_seq][:limit]
    monkeypatch.setattr("ccwa.query.timeline_service.read_records", records)
    page = read(system, "sessions.timeline", {"session":session,"turn_id":second_turn,"limit":1,"snapshot_id":directory["snapshot_id"]}, {"id":session})
    assert page["data"]["coverage"]["total_steps"] == 2 and page["coverage"]["selected"] == 2
    assert page["next"]["page"]
    tail = read(system, "sessions.timeline", {"cursor":token(page)}, {"id":session})
    assert len(tail["data"]["nodes"]) == 1 and tail["next"]["page"] is None
    with pytest.raises(AppError) as error:
        read(system, "sessions.timeline", {"cursor":token(page),"turn_id":"different"}, {"id":session})
    assert error.value.code == "cursor_mismatch"


def test_empty_turn_id_is_rejected(system):
    with pytest.raises(AppError) as error:
        system[3].read("sessions.timeline", {"turn_id":""})
    assert error.value.code == "bad_parameter"
