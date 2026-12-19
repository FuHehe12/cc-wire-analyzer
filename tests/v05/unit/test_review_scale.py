"""Actual 535-record store, including a 300-step tool loop."""
import json
import time

from ccwa.query.timeline_workers import TimelinePublisher
from ccwa.query.workers import ReplayWorkers
from test_timeline_store import system, record, read


def test_peak_working_set_samples_without_starting_a_process(monkeypatch):
    import os
    import subprocess
    import sys
    from support.benchmark import working_set_peak

    def unexpected_launch(*args, **kwargs):
        raise AssertionError("Memory sampling must not depend on starting a shell")

    monkeypatch.setattr(subprocess, "Popen", unexpected_launch)
    first = working_set_peak(os.getpid())
    if sys.platform in {"win32", "linux"}:
        assert working_set_peak(os.getpid()) >= first > 0
    else:
        assert first is None


def test_535_records_and_300_step_conversation_measure_full_first_rebuild(system, tmp_path, monkeypatch):
    from ccwa.store.timeline_spool import TimelineSpool
    import ccwa.query.timeline_build as build
    phases = {}
    phase = TimelineSpool.phase
    def timed(self, name, action):
        before = time.monotonic()
        result = phase(self, name, action)
        phases[name] = round(time.monotonic()-before, 2)
        print(json.dumps({"phase":name,"seconds":phases[name]}),flush=True)
        return result
    monkeypatch.setattr(TimelineSpool, "phase", timed)
    publish = build.publish
    def timed_publish(*args):
        before = time.monotonic()
        result = publish(*args)
        phases['publish'] = round(time.monotonic()-before, 2)
        return result
    monkeypatch.setattr(build, "publish", timed_publish)
    started = time.monotonic()
    messages = [{"role":"user","content":"Read every fixture in order and report completion."}]
    for index in range(300):
        call = {"type":"tool_use","id":f"call-{index}","name":"Read","input":{"file_path":f"fixture-{index}.txt"}}
        response = {"id":f"response-{index}","type":"message","role":"assistant","model":"synthetic",
            "content":[call] if index<299 else [{"type":"text","text":"done"}],
            "stop_reason":"tool_use" if index<299 else "end_turn","usage":{"input_tokens":index+3,"output_tokens":8}}
        record(system,session="scale-loop",stamp=1780185500000000+index,
            request={"model":"synthetic","max_tokens":64,"system":"You are Claude Code.","messages":list(messages)},response=response)
        messages.extend([{"role":"assistant","content":[call]},
            {"role":"user","content":[{"type":"tool_result","tool_use_id":call['id'],"content":f"fixture result {index}"}]}])
    for index in range(235):
        record(system,session=f"independent-{index}",stamp=1780185500000400+index)
    recorded = time.monotonic()
    print(json.dumps({"phase":"recorded","records":535,"seconds":round(recorded-started,2),"root":str(tmp_path)}),flush=True)
    workers = ReplayWorkers(system[0],system[2],lambda:None)
    staged = [workers.replay_day(day) for day in system[0].get_watermarks()]
    parsed = time.monotonic()
    print(json.dumps({"phase":"parsed","seconds":round(parsed-recorded,2)}),flush=True)
    result = TimelinePublisher(system[0],system[2]).refresh(staged)
    indexed = time.monotonic()
    page = read(system,"sessions.list",{"client_session_id":"scale-loop"})
    session = page['data']['items'][0]
    assert session['step_count'] == 300 and session['turn_count'] == 1
    assert result['steps'] == 535
    elapsed = time.monotonic()
    sizes = {name:sum(p.stat().st_size for p in tmp_path.rglob(name)) for name in ('raw.sqlite','derived.sqlite')}
    report = {"records":535,"loop_steps":300,"raw_bytes":sizes['raw.sqlite'],"derived_bytes":sizes['derived.sqlite'],
        "record_seconds":round(recorded-started,2),"parse_seconds":round(parsed-recorded,2),
        "timeline_seconds":round(indexed-parsed,2),"query_seconds":round(elapsed-indexed,2), "phases":phases}
    (tmp_path/'scale-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report),flush=True)
    from test_query_scale_budgets import assert_question_budgets
    assert_question_budgets(system)
