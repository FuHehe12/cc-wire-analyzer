"""A normal recorder shutdown must not reparse an unchanged tool conversation."""
import asyncio
from concurrent.futures import ThreadPoolExecutor

from ccwa.query.workers import ReplayWorkers
from ccwa.store import CaptureStore
from test_timeline_store import system, record, publish


def test_shutdown_only_commit_preserves_published_timeline(system, monkeypatch):
    raw, _, derived, *_ = system
    history = [{"role":"user", "content":"Read both fixtures."}]
    for number in range(3):
        call = {"type":"tool_use", "id":f"call-{number}", "name":"Read", "input":{"path":f"{number}.txt"}}
        response = {"id":f"r-{number}", "type":"message", "role":"assistant", "model":"synthetic",
            "content":[call] if number < 2 else [{"type":"text", "text":"done"}],
            "stop_reason":"tool_use" if number < 2 else "end_turn"}
        record(system, stamp=1780185500000000+number,
            request={"model":"synthetic", "messages":list(history)}, response=response)
        history.extend([{"role":"assistant", "content":[call]},
            {"role":"user", "content":[{"type":"tool_result", "tool_use_id":call["id"], "content":"fixture data"}]}])
    publish(system)
    from ccwa.core.ids import DayRef
    watermark = raw.get_watermarks()[0]
    day = DayRef(watermark["source_id"], watermark["day"])
    before = derived.get_generation(day)
    raw.close()
    reopened = CaptureStore(raw.root).start()
    try:
        assert reopened.get_watermarks()[0]["commit_seq"] == watermark["commit_seq"]+1
        workers = ReplayWorkers(reopened, derived, lambda:None)
        calls = []
        replay = workers.replay_day
        def counted(*args, **kwargs):
            calls.append(args[0])
            return replay(*args, **kwargs)
        monkeypatch.setattr(workers, "replay_day", counted)
        async def cycle():
            await workers._cycle(asyncio.get_running_loop())
        with ThreadPoolExecutor(max_workers=2) as pool:
            workers.executor = pool
            asyncio.run(cycle())
            assert calls == [], "run_end alone triggered protocol and timeline rebuilding"
            assert derived.get_generation(day) == before
            # A real new request still changes the published conversation.
            record((reopened,), session="new-session", stamp=1780185500000100)
            asyncio.run(cycle())
        assert len(calls) == 1
        assert derived.get_generation(day) != before
    finally:
        reopened.close()
