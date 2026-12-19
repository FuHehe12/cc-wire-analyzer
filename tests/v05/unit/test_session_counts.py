"""Q-03 asks for twenty session summaries, not the repeated input bodies."""
from uuid import UUID

import pytest

from ccwa.core.errors import AppError
from ccwa.query.cursors import canonical
from test_timeline_jobs import assemble, token
from test_timeline_store import publish, read, record, system


RANGE = {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"}
COUNTS = {"fields": "counts", "max_bytes": 16384}
STAMP = 1780185599999900


def task(text):
    return {"model": "synthetic", "max_tokens": 20, "messages": [{"role": "user", "content": text}]}


def test_twenty_multibyte_inputs_fit_one_page_with_native_ids_and_all_counts(system):
    ids = [str(UUID(int=n+1)) for n in range(20)]
    for n, sid in enumerate(ids):
        record(system, session=sid, stamp=STAMP+n, request=task("代码审查😀"*80+f"task-{n:02d}"))
    publish(system)
    legacy = read(system, params=RANGE | {"max_bytes": 65536})["data"]["items"]
    assert len(legacy) == 20
    assert all(row["input_preview"] == row["last_input_preview"] == "代码审查😀"*51+"代" for row in legacy)
    result = read(system, params=RANGE | COUNTS)
    assert result["data"]["fields"] == "counts"
    assert len(canonical(result)) <= 16384 and result["next"]["page"] is None
    assert result["coverage"]["complete"] and result["coverage"]["selected"] == 20
    rows = result["data"]["items"]
    assert [r["client_session_id"] for r in rows] == ids[::-1]
    for row, original in zip(rows, legacy, strict=True):
        for k in ("session_id", "source_id", "client", "client_session_id", "first_seen_at", "last_seen_at",
                  "last_input_at", "turn_count", "step_count", "tool_count", "error_count", "membership_state", "coverage"):
            assert row[k] == original[k]
        assert not {"input_preview", "last_input_preview", "actors"} & row.keys()
        assert row["actor_id_count"] == len(original["actors"])
        assert row["subagent_step_count"] == 0
    narrowed = read(system, params=RANGE | COUNTS | {"q": "task-08", "order": "recent_input"})
    assert narrowed["data"]["items"] == [rows[11]]


def test_distinct_actor_ids_are_not_agent_or_request_counts(system):
    for n, actor in enumerate([None, "worker-a", "worker-a", "worker-b"]):
        request = task("Read a file")
        if actor:
            request["system"] = "x-anthropic-billing-header: cc_version=2.1.280; cc_is_subagent=true;"
        record(system, actor=actor, stamp=STAMP+n, request=request)
    publish(system)
    full = read(system)["data"]["items"][0]
    row = read(system, params=COUNTS | {"client_session_id": "s"})["data"]["items"][0]
    assert row["step_count"] == 4
    assert row["actor_id_count"] == len(full["actors"]) == 2
    assert row["subagent_step_count"] == 3


def test_claude_actor_header_identifies_subagent_executor_by_default(system):
    record(system, actor="worker-a")
    publish(system)
    row = read(system, params=COUNTS | {"client_session_id": "s"})["data"]["items"][0]
    assert row["actor_id_count"] == 1
    assert row["subagent_step_count"] == 1


def test_counts_do_not_expand_cursor_or_change_frozen_members(system):
    for n in range(3):
        record(system, session=str(n), stamp=STAMP+n)
    publish(system)
    first = read(system, params=RANGE | COUNTS | {"limit": 1})
    regular = read(system, params=RANGE | {"limit": 1})
    with pytest.raises(AppError) as bad:
        read(system, params={"cursor": token(regular), "fields": "counts"})
    assert bad.value.code == "cursor_mismatch"
    with pytest.raises(AppError) as bad:
        read(system, params=RANGE | {"fields": "timing"})
    assert bad.value.code == "bad_parameter"
    record(system, session="1", stamp=STAMP+5)
    publish(system)
    second = read(system, params={"cursor": token(first)})
    assert second["snapshot_id"] == first["snapshot_id"] and second["data"]["fields"] == "counts"
    assert [(r["client_session_id"], r["step_count"]) for r in second["data"]["items"]] == [("1", 1)]
    newer = read(system, params=RANGE | COUNTS | {"client_session_id": "1"})
    assert newer["data"]["items"][0]["step_count"] == 2


def test_frozen_job_pages_match_direct_counts_and_preserve_exclusions(system):
    for n in range(4):
        record(system, session=str(n), stamp=STAMP+n)
    publish(system)
    sid = read(system, params=RANGE)["data"]["items"][-1]["session_id"]
    args = RANGE | COUNTS | {"exclude_session": sid}
    direct = read(system, params=args)["data"]["items"]
    assert len(direct) == 3
    manager, reads = assemble(system)
    try:
        page = reads.read("sessions.list", args | {"limit": 2})
        assert page["data"]["job"] and manager.wait_idle(20)
        seen = []
        while page["next"]["page"]:
            page = reads.read("sessions.list", {"cursor": token(page)})
            assert page["data"]["fields"] == "counts"
            assert len(canonical(page)) <= 16384
            seen.extend(page["data"]["items"])
        assert seen == direct
    finally:
        manager.close()


def test_cross_day_steps_list_session_pagination_resumes_cleanly(system, monkeypatch):
    from ccwa.query import reads as reads_mod
    day_two = STAMP - 1_000_000
    day_one = day_two - 86_400_000_000
    for n in range(6):
        record(system, session="s-a", stamp=day_one + n, request=task(f"a-d1-{n}"))
        record(system, session="s-b", stamp=day_one + 100 + n, request=task(f"b-d1-{n}"))
    for n in range(6):
        record(system, session="s-a", stamp=day_two + n, request=task(f"a-d2-{n}"))
        record(system, session="s-b", stamp=day_two + 100 + n, request=task(f"b-d2-{n}"))
    assert len(system[0].get_days()) == 2
    publish(system)
    sessions = {row["client_session_id"]: row["session_id"] for row in read(system, params=RANGE)["data"]["items"]}
    sid_a = sessions["s-a"]
    ticks = iter(float(i) for i in range(1000))
    monkeypatch.setattr(reads_mod.time, "monotonic", lambda: next(ticks))
    manager, reader = assemble(system)
    try:
        # Force time-slice split across two days and verify continuation returns all 12 steps.
        seen, page = [], reader.read("steps.list", RANGE | {"session": sid_a, "limit": 50, "max_bytes": 524288})
        assert page["next"]["page"] is not None
        assert page["coverage"]["complete"] is False and "scan_pending" in page["coverage"]["reasons"]
        seen.extend(page["data"]["items"])
        while page["next"]["page"]:
            page = reader.read("steps.list", {"cursor": token(page)})
            seen.extend(page["data"]["items"])
        assert len(seen) == 12 and len({item["step_id"] for item in seen}) == 12
        assert all(item["session_id"] == sid_a for item in seen)
        assert page["coverage"]["complete"] is True and page["coverage"]["selected"] == 12
        # Tight max_bytes split must also mark incomplete until the final page.
        page = reader.read("steps.list", RANGE | {"exclude_session": sid_a, "limit": 50, "max_bytes": 4096})
        assert page["next"]["page"] is not None
        assert page["coverage"]["complete"] is False and page["coverage"]["selected"] is None
        excluded = list(page["data"]["items"])
        while page["next"]["page"]:
            page = reader.read("steps.list", {"cursor": token(page)})
            excluded.extend(page["data"]["items"])
        assert len(excluded) == 12 and all(item["session_id"] != sid_a for item in excluded)
        assert page["coverage"]["complete"] is True and page["coverage"]["selected"] == 12
    finally:
        manager.close()
