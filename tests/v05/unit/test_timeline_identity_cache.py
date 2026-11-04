"""Old ownership rules rebuild without new wire facts; frozen reads stay old."""
import asyncio
from concurrent.futures import ThreadPoolExecutor

from ccwa.core.ids import DayRef
from ccwa.query import timeline_workers
from ccwa.query.workers import ReplayWorkers
from ccwa.timeline import indexed_turns, kinds, types
from test_timeline import reply
from test_timeline_store import system, record, publish, read


def test_old_identity_rule_cache_rebuilds_and_preserves_frozen_snapshot(system, monkeypatch):
    initial = [{"role": "user", "content": "read fixture"}]
    call = {"type": "tool_use", "id": "call", "name": "Read", "input": {"file_path": "fixture.txt"}}
    first = record(system, actor="a", request={"model": "synthetic", "max_tokens": 20, "messages": initial},
        response=reply("") | {"model": "synthetic", "content": [call], "stop_reason": "tool_use"})
    second = record(system, actor="b", stamp=1780185600000000,
        request={"model": "synthetic", "max_tokens": 20, "messages": initial + [
            {"role": "assistant", "content": [call]}, {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "call", "content": "fixture"}]}]})
    # Build a legacy-rule cache through the actual publisher, reproducing its
    # absent ownership guard. No hand-edited SQLite or Git checkout is needed.
    with monkeypatch.context() as legacy:
        legacy.setattr(types, "RULE_VERSION", "2026-11-04.1")
        legacy.setattr(kinds, "RULE_VERSION", "2026-11-04.1")
        legacy.setattr(timeline_workers, "RULE_VERSION", "2026-11-04.1")
        legacy.setattr(indexed_turns, "accepts_turn_identity", lambda _known, _member: True)
        publish(system)
    old = read(system)
    old_sid = old["data"]["items"][0]["session_id"]
    old_args = {"snapshot_id": old["snapshot_id"]}
    old_outline = read(system, "sessions.get", old_args, {"id": old_sid})
    assert old_outline["data"]["turns"][0]["step_ids"] == [first.step_id, second.step_id]
    assert old_outline["data"]["unresolved_step_ids"] == []
    raw, _, derived = system[:3]
    day = DayRef(raw.source_id, first.day)
    before_root = derived.get_generation(day)
    before_watermarks = raw.get_watermarks()
    assert derived.generation_info(day, before_root)["versions"]["timeline"] == "2026-11-04.1"
    workers = ReplayWorkers(raw, derived, lambda: None)
    async def cycle():
        await workers._cycle(asyncio.get_running_loop())
    with ThreadPoolExecutor(max_workers=2) as pool:
        workers.executor = pool
        asyncio.run(cycle())
    after_root = derived.get_generation(day)
    assert raw.get_watermarks() == before_watermarks
    assert after_root != before_root
    assert workers.health["failed_count"] == 0
    assert derived.generation_info(day, after_root)["versions"]["timeline"] == types.RULE_VERSION
    current = read(system)
    new_sid = current["data"]["items"][0]["session_id"]
    assert new_sid != old_sid
    current_outline = read(system, "sessions.get", {"session": new_sid}, {"id": new_sid})
    assert current_outline["data"]["turns"][0]["step_ids"] == [first.step_id]
    assert current_outline["data"]["unresolved_step_ids"] == [second.step_id]
    assert read(system, "sessions.get", old_args, {"id": old_sid})["data"] == old_outline["data"]
