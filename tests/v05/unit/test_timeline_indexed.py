"""Synthetic known histories test disk phases, cross-batch edges and memory."""
from dataclasses import replace
import gc
import tracemalloc

import pytest

from ccwa.protocol.types import to_dict
from ccwa.store.timeline_spool import TimelineSpool
from ccwa.timeline.codec import encode, decode
from ccwa.timeline.content import reader_for
from ccwa.timeline.indexed import rebuild, projection
from ccwa.timeline.service import rebuild as reference
from ccwa.timeline import indexed_context
from ccwa.timeline.types import Relation, ObjectRef
from test_timeline import make_step, reply, cc_headers, cumulative_steps
from test_timeline_tools_timing import tool_response, tool_history
from test_timeline_references import response_step
import json


def test_compact_work_fields_reject_spoofed_and_incomplete_dtos(tmp_path):
    step = make_step(1, headers=cc_headers())
    raw = encode(step)
    assert isinstance(raw["fields"], list)
    assert decode(json.loads(json.dumps(raw))) == step
    with pytest.raises(ValueError):
        decode(raw | {"fields": raw["fields"][:-1]})
    with pytest.raises(ValueError):
        decode(raw | {"$dto": "NotAStoredType"})
    value = {"$dto": "Step", "$uuid": "plain text", "$bytes": "synthetic", "fields": ("a",)}
    with TimelineSpool(tmp_path, encode, decode) as work:
        work.put("synthetic", "marker", value)
        assert work.get("synthetic", "marker") == value


def test_stream_coordinates_share_only_identical_exchange_keys(tmp_path):
    from ccwa.protocol.types import OriginRef

    key = make_step(1).parsed.exchange_key
    other = make_step(2).parsed.exchange_key
    refs = tuple(OriginRef(key, "response", json_pointer="/choices/0/delta/content", event_index=n,
        decoded_span=(n, n+1) if n else None, raw_spans=((n, n+1), (n+4, n+5)) if n else (),
        ready_arrival_seq=n+1, mapping="exact", operation="append", content_field="text", semantic_bytes=n)
        for n in range(96))
    old = {"$tuple": [encode(r) for r in refs]}
    assert decode(json.loads(json.dumps(old))) == refs
    packed = json.dumps(encode(refs))
    assert packed.count(str(key.exchange_id)) == 1
    assert decode(json.loads(packed)) == refs
    with pytest.raises(ValueError):
        decode(json.loads(packed) | {"rows": [[]]})
    with pytest.raises(ValueError):
        decode(json.loads(packed) | {"$origins": "not an exchange key"})
    mixed = (*refs, "boundary", replace(refs[-1], exchange_key=other))
    split = (refs[0], mixed[-1])
    value = {"$origins": "input", "$arrivals": "text", "mixed": mixed, "split": split}
    with TimelineSpool(tmp_path, encode, decode, identity={"sample": "stream"}) as work:
        work.phase("stage", lambda: work.put("data", 1, (refs, value)))
    with TimelineSpool(tmp_path, encode, decode, identity={"sample": "stream"}) as work:
        assert work.get("data", 1) == (refs, value)
        work.complete = True


def test_many_arrival_times_preserve_every_clock_and_protocol_field(tmp_path):
    from ccwa.timeline.types import TimePoint

    base = make_step(13, headers=cc_headers())
    arrivals = tuple((n, TimePoint("run" if n % 2 else "other", n*13, None if n % 3 else 0))
                     for n in range(1, 101))
    step = replace(base, arrivals=arrivals)
    old = {"$tuple": [encode(p) for p in arrivals]}
    assert decode(json.loads(json.dumps(old))) == arrivals
    assert len(json.dumps(encode(arrivals))) < len(json.dumps(old))
    with TimelineSpool(tmp_path, encode, decode) as work:
        work.add_step(step)
        assert work.step(base.step_id) == step
        assert list(work.steps()) == [step]
    compare(tmp_path, [step])


def compare(tmp_path, steps):
    reader = reader_for(steps)
    expected = reference(steps)
    with TimelineSpool(tmp_path, encode, decode) as work:
        for step in reversed(steps):
            work.add_step(step)
        rebuild(work, reader)
        for step in steps:
            sid = step.step_id
            actual = projection(work, step)
            assert actual["membership"] == to_dict(expected.memberships[sid])
            assert actual["thread"] == to_dict(expected.thread_by_step[sid])
            assert actual["classification"] == to_dict(expected.classifications[sid])
            assert actual["context"] == to_dict(expected.contexts[sid])
            assert actual["timing"] == to_dict(expected.timings[sid])
            turn = next((t for t in expected.turns if sid in t.step_ids), None)
            assert actual["turn"] == (to_dict(replace(turn, step_ids=(sid,))) if turn else None)
            assert actual["node"] == next(to_dict(n) for n in expected.graph["nodes"] if n["step_id"] == sid)
            assert {r["relation_id"] for r in actual["edges"]} == {
                r.relation_id for r in expected.relations if
                {r.from_ref.id, r.to_ref.id} & {sid, actual["membership"]["session_id"], actual["membership"]["actor_id"],
                    *[c.tool_call_id for c in expected.pairing.calls if c.step_id == sid]}}
            assert actual["calls"] == [to_dict(c) for c in expected.pairing.calls if c.step_id == sid]
            history = [to_dict(p) for p in expected.pairing.history_only if p["step_id"] == sid]
            assert sorted(actual["history_only"], key=lambda p: p["part_id"]) == sorted(
                history, key=lambda p: p["part_id"])
            assert sorted(actual["results"], key=lambda r:r["occurrence_id"]) == sorted(
                [to_dict(r) for r in expected.pairing.results if r.step_id == sid], key=lambda r:r["occurrence_id"])


def test_immediately_preceding_history_uses_the_ordered_row_only_when_ids_match(tmp_path, monkeypatch):
    steps = cumulative_steps(8)
    reader = reader_for(steps)
    with TimelineSpool(tmp_path, encode, decode) as work:
        for step in steps:
            work.add_step(step)
        indexed_context.prepare(work, reader)
        with monkeypatch.context() as patch:
            patch.setattr(work, "step", lambda _: pytest.fail("read the adjacent protocol twice"))
            indexed_context.contexts(work, reader)
        for a, b in zip(steps, steps[1:]):
            assert work.get("contexts", b.step_id).predecessors == (a.step_id,)


@pytest.mark.parametrize("earlier", [2, 66])
def test_copied_history_only_loads_earlier_steps_and_reads_current_request_once(tmp_path, monkeypatch, earlier):
    from ccwa.timeline.context import ContextIndex, find_predecessors
    from ccwa.timeline.types import ContextBudget, TimePoint

    # Even identical wall and monotonic times have a deterministic final key.
    stamp = TimePoint("same", 123, 456)
    by_number = {i: make_step(i, response=reply("shared"), started=stamp) for i in range(1, earlier+6)}
    order = sorted(by_number, key=lambda i: by_number[i].order())
    current = make_step(order[earlier], started=stamp, messages=[
        {"role": "user", "content": "hello"}, {"role": "assistant", "content": "shared"},
        {"role": "user", "content": "continue"}])
    by_number[order[earlier]] = current
    steps = [by_number[i] for i in order]
    reader = reader_for(steps)
    expected = find_predecessors(current, ContextIndex(steps, reader))
    assert expected.reason == ("ambiguous_history" if earlier == 2 else "candidate_budget_exceeded")
    assert expected.examined + expected.remaining == earlier

    with TimelineSpool(tmp_path, encode, decode, identity={"case": earlier}) as work:
        for step in reversed(steps):
            work.add_step(step)
        work.phase("prepare", lambda: indexed_context.prepare(work, reader))
    with TimelineSpool(tmp_path, encode, decode, identity={"case": earlier}) as work:
        def forbidden(ref):
            pytest.fail("text read beyond comparison budget")
        over = indexed_context.predecessors(work, current, forbidden, ContextBudget(text_bytes=0))
        assert over.examined == 0 and over.remaining == earlier
        reads, inputs = [], []
        load, sequence = work.step, indexed_context.sequence
        def observed(sid):
            reads.append(sid)
            return load(sid)
        def counted(parsed, direction, *args, **kwargs):
            if parsed.exchange_key == current.parsed.exchange_key and kwargs.get("content", True):
                inputs.append(direction)
            return sequence(parsed, direction, *args, **kwargs)
        monkeypatch.setattr(work, "step", observed)
        monkeypatch.setattr(indexed_context, "sequence", counted)
        indexed_context.contexts(work, reader)
        assert work.get("contexts", current.step_id) == expected
        assert set(reads) <= {s.step_id for s in steps[:earlier]}
        assert inputs == ["request"]
        work.complete = True


def test_indexed_matches_pure_rules_for_cumulative_and_copied_histories(tmp_path):
    compare(tmp_path, cumulative_steps(36))
    first = make_step(50, response=reply("one"))
    duplicate = make_step(51, response=reply("one"))
    next_step = make_step(52, messages=[{"role":"user","content":"hello"}, {"role":"assistant","content":[{"type":"text","text":"one"}]}, {"role":"user","content":"again"}])
    compare(tmp_path, [first, duplicate, next_step])


def test_successful_scopes_skip_reloading_request_text_for_nonexistent_retries(tmp_path, monkeypatch):
    from ccwa.timeline import indexed_turns
    steps = cumulative_steps(8)
    failed = replace(make_step(91, headers=cc_headers("retry"), client="claude", version="2.1.280"),
                     status="network_error", ended=None)
    retry = make_step(92, headers=cc_headers("retry"), client="claude", version="2.1.280")
    other = make_step(93, headers=cc_headers("independent"), client="claude", version="2.1.280")
    original = indexed_turns.request_key
    seen = []
    def checked(step, reader):
        seen.append(step.step_id)
        return original(step, reader)
    monkeypatch.setattr(indexed_turns, "request_key", checked)
    compare(tmp_path, [*steps, failed, retry, other])
    assert set(seen) == {failed.step_id, retry.step_id}


def test_indexed_preserves_tool_pairing_and_retry(tmp_path):
    response = reply("unused") | {"content":[{"type":"tool_use","id":"call","name":"Read","input":{"path":"synthetic"}}], "stop_reason":"tool_use"}
    first = make_step(1, response=response, headers=cc_headers(actor="a"), client="claude", version="2.1.280")
    second = make_step(2, messages=[{"role":"user","content":"hello"}, {"role":"assistant","content":response["content"]},
        {"role":"user","content":[{"type":"tool_result","tool_use_id":"call","content":"complete"}]}], headers=cc_headers(actor="a"), client="claude", version="2.1.280")
    third = replace(make_step(3, headers=cc_headers(actor="a"), client="claude", version="2.1.280"), status="network_error", ended=None)
    fourth = make_step(4, headers=cc_headers(actor="a"), client="claude", version="2.1.280")
    compare(tmp_path, [first, second, third, fourth])


def test_tool_pairing_does_not_reload_whole_histories_per_occurrence(tmp_path, monkeypatch):
    """Order checks on repeated history use the existing order index."""
    from ccwa.timeline import indexed_tools
    messages, steps = [{"role":"user", "content":"hello"}], []
    for number in range(18):
        call = {"type":"tool_use", "id":f"c{number}", "name":"Read", "input":{"path":f"f{number}"}}
        response = reply("unused") | {"content":[call], "stop_reason":"tool_use"}
        steps.append(make_step(number+1, messages=list(messages), response=response, headers=cc_headers("s")))
        messages.extend([{"role":"assistant", "content":[call]},
            {"role":"user", "content":[{"type":"tool_result", "tool_use_id":call['id'], "content":str(number)}]}])
    original, full_reads, metadata_reads = indexed_tools.pair, [], []
    scope_reads, actor_reads = [], []
    def measured(work, reader):
        lookup = work.step
        get = work.get
        linked, count = work.linked, work.count
        def links(bucket, group, **opts):
            if bucket == "calls_scope":
                scope_reads.append(group)
            return linked(bucket, group, **opts)
        def counts(bucket, group=None):
            if bucket == "actors":
                actor_reads.append(group)
            return count(bucket, group)
        def watched(sid):
            full_reads.append(sid)
            return lookup(sid)
        def counted(bucket, name, default=None):
            if bucket in {'calls','members','ancestry','contexts','order'}:
                metadata_reads.append(bucket)
            return get(bucket,name,default)
        with monkeypatch.context() as patch:
            patch.setattr(work, "step", watched)
            patch.setattr(work, "get", counted)
            patch.setattr(work, "linked", links)
            patch.setattr(work, "count", counts)
            return original(work, reader)
    monkeypatch.setattr(indexed_tools, "pair", measured)
    compare(tmp_path, steps)
    assert len(full_reads) <= len(steps), "Pairing reloaded cumulative protocol DTOs for every old result"
    assert len(metadata_reads) < 500, "Pairing repeatedly decoded unchanged membership/ancestry/call metadata"
    assert len(scope_reads) <= sum(range(len(steps)))
    assert not actor_reads


def test_same_step_server_result_does_not_prove_a_historical_client_call(tmp_path):
    response = tool_response() | {"content": [
        {"type": "server_tool_use", "id": "s", "name": "web_search", "input": {"query": "q"}},
        {"type": "web_search_tool_result", "tool_use_id": "s", "content": "response"}]}
    step = make_step(1, messages=tool_history("earlier", "s"), response=response)
    pairing = reference([step]).pairing
    assert [p["call_id"] for p in pairing.history_only] == ["s"]
    assert sorted(r.pairing_state for r in pairing.results) == ["history_only", "paired"]
    compare(tmp_path, [step])


def test_request_result_does_not_hide_unrelated_history_in_another_actor(tmp_path):
    opts = {"client": "claude", "version": "2.1.280"}
    steps = [make_step(1, response=tool_response(), headers=cc_headers("s", "first"), **opts),
             make_step(2, messages=tool_history(), headers=cc_headers("s", "first"), **opts),
             make_step(3, messages=tool_history(), headers=cc_headers("s", "second"), **opts)]
    # The second actor has copied the first actor's exact history. The original
    # call was captured, but the other actor's result cannot be assigned to it.
    shared = reference(steps)
    assert [r.pairing_state for r in shared.pairing.results] == ["paired", "history_only"]
    assert shared.contexts[steps[-1].step_id].predecessors == (steps[0].step_id,)
    assert not shared.pairing.history_only
    compare(tmp_path, steps)

    # Same call ID in a distinct conversation has no such predecessor.
    separate = tool_history()
    separate[0]["content"] = "unrelated task"
    steps[-1] = make_step(3, messages=separate, headers=cc_headers("s", "second"), **opts)
    pairing = reference(steps).pairing
    assert [r.pairing_state for r in pairing.results] == ["paired", "history_only"]
    assert [p["step_id"] for p in pairing.history_only] == [steps[-1].step_id]
    compare(tmp_path, steps)


@pytest.mark.parametrize("case", ["cycle", "duplicate_response", "actors", "late_results", "server", "trigger", "missing"])
def test_disk_rules_preserve_edge_and_tool_evidence_cases(tmp_path, case):
    options = {"client":"claude", "version":"2.1.280", "headers":cc_headers("s", "a")}
    if case == "cycle":
        steps = [response_step(1,"r1","r2"),response_step(2,"r2","r1")]
    elif case == "duplicate_response":
        steps = [response_step(1,"r1"),response_step(2,"r2","r1"),response_step(3,"r1")]
    elif case == "actors":
        steps = [make_step(1,response=tool_response(),**options),
            make_step(2,response=tool_response(),**(options | {"headers":cc_headers("s","b")})),
            make_step(3,messages=tool_history(),**(options | {"headers":cc_headers("s")}))]
    elif case == "late_results":
        steps = [make_step(1,response=tool_response(),**options),
            *[make_step(n,messages=tool_history("same" if n<4 else "changed"),**options) for n in (2,3,4)]]
    elif case == "server":
        response = tool_response() | {"content":[{"type":"server_tool_use","id":"s","name":"web_search","input":{"query":"q"}},
            {"type":"web_search_tool_result","tool_use_id":"s","content":"reported response"}]}
        steps = [make_step(1,response=response)]
    elif case == "trigger":
        response = tool_response()
        response["content"][0]["name"] = "subagent"
        history = tool_history(json.dumps({"sessionID":"child"}))
        history[1]["content"][0]["name"] = "subagent"
        steps = [make_step(1,client="opencode",version="2.0.15",headers=(("x-opencode-session","parent"),),response=response),
            make_step(2,client="opencode",version="2.0.15",headers=(("x-opencode-session","child"),("x-parent-session-id","parent"))),
            make_step(3,client="opencode",version="2.0.15",headers=(("x-opencode-session","parent"),),messages=history)]
    else:
        step = make_step(1,system="You are Claude Code.",**options)
        steps = [replace(step,parsed=replace(step.parsed,content=None))]
    compare(tmp_path, steps)


def test_phase_restart_skips_committed_index_and_rolls_back_partial_phase(tmp_path):
    steps = cumulative_steps(3)
    reader = reader_for(steps)
    with pytest.raises(RuntimeError):
        with TimelineSpool(tmp_path, encode, decode, identity={"frozen":"same"}) as work:
            def stage():
                for step in steps:
                    work.add_step(step)
            work.phase("stage", stage)
            work.phase("prepare", lambda: indexed_context.prepare(work, reader))
            def fail():
                work.put("partial", "bad", True)
                raise RuntimeError("interrupted")
            work.phase("contexts", fail)
    with TimelineSpool(tmp_path, encode, decode, identity={"frozen":"same"}) as work:
        assert not work.has("partial", "bad")
        work.phase("prepare", lambda: pytest.fail("completed index rebuilt"))
        rebuild(work, reader)
        assert work.count("members") == 3
        assert projection(work, steps[-1])["context"]["predecessors"] == [steps[-2].step_id]
        work.complete = True
    assert not list(tmp_path.glob("*.sqlite"))


def test_disk_graph_cycle_crosses_many_index_batches(tmp_path):
    with TimelineSpool(tmp_path, encode, decode) as work:
        for number in range(12000):
            edge = Relation(str(number), "context", ObjectRef("step", str(number)), ObjectRef("step", str(number+1)), "inferred", ())
            work.put("relations", edge.relation_id, edge)
        edge = Relation("closing", "context", ObjectRef("step", "12000"), ObjectRef("step", "0"), "reported", ())
        work.put("relations", edge.relation_id, edge)
        indexed_context.check_relations(work)
        assert work.count("relations") == 12001
        assert all(r.state == "conflict" for r in work.values("relations"))


def test_large_history_has_bounded_python_working_set(tmp_path):
    # Per-step payload stays constant. 6x history must not produce 6x retained
    # Python memory; SQLite's explicitly bounded page cache is additional 2 MiB.
    def measure(count):
        gc.collect()
        tracemalloc.start()
        with TimelineSpool(tmp_path, encode, decode) as work:
            for number in range(count):
                step = make_step(number+1, messages=[{"role":"user","content":f"independent {number}"}],
                    headers=cc_headers(), client="claude", version="2.1.280")
                work.add_step(step)
            # Content reader resolves only the current record using a disk lookup.
            for step in work.steps():
                for read_ref, chunks in (step.parsed.content or {}).items():
                    work.put("fixture_content", read_ref, b"".join(chunks))
            rebuild(work, lambda ref: work.get("fixture_content", ref.read_ref))
            assert work.count("members") == count
            peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        return peak
    small, large = measure(100), measure(600)
    print({"steps": [100, 600], "python_peak_bytes": [small, large]})
    assert large < small*2.5, (small, large)
    assert large < 24*1024*1024, large


def test_no_tool_parts_need_no_second_history_scan_for_pairing(tmp_path, monkeypatch):
    from ccwa.timeline import indexed_tools

    def unnecessary(*args):
        pytest.fail("Tool pairing scanned a history with no tool calls or results")

    monkeypatch.setattr(indexed_tools, "pair", unnecessary)
    compare(tmp_path, [make_step(i, headers=cc_headers()) for i in range(1, 9)])


def test_prepare_checkpoint_without_tool_hint_still_pairs(tmp_path, monkeypatch):
    original = indexed_context.prepare

    def earlier(work, reader):
        original(work, reader)
        return None

    monkeypatch.setattr(indexed_context, "prepare", earlier)
    options = {"client": "claude", "version": "2.1.280", "headers": cc_headers("s", "actor")}
    compare(tmp_path, [make_step(1, response=tool_response(), **options),
                       make_step(2, messages=tool_history("hello"), **options)])


def test_pair_uses_one_ordered_pass_and_no_per_step_history_spill(tmp_path, monkeypatch):
    from ccwa.timeline import indexed_tools
    options = {"client": "claude", "version": "2.1.280", "headers": cc_headers("s", "actor")}
    steps = [make_step(1, response=tool_response(), **options)]
    for i, value in enumerate(["one", "two", "one", "two", "three", "one"], 2):
        steps.append(make_step(i, messages=tool_history(value), **options))
    original = indexed_tools.pair
    def measured(work, reader):
        scans = []
        full_scan = work.steps
        def scan():
            scans.append(True)
            yield from full_scan()
        with monkeypatch.context() as patch:
            patch.setattr(work, "steps", scan)
            original(work, reader)
        assert len(scans) == 1
        calls = list(work.linked("step_calls", steps[0].step_id))
        assert len(calls) == 1
        matches = list(work.linked("paired_results", calls[0]))
        assert len(matches) == 6
        assert all(len(match) == 3 and isinstance(match[2], bool) for match in matches)
        assert sum(unique for _, _, unique in matches) == 3
        for step in steps:
            assert not work.count("history", step.step_id)
            assert not work.count("step_results", step.step_id)
    monkeypatch.setattr(indexed_tools, "pair", measured)
    compare(tmp_path, steps)


def test_duplicate_result_requires_identical_bytes_even_on_digest_collision(tmp_path):
    from ccwa.protocol.types import ContentRef
    from ccwa.timeline.indexed_tools import duplicate_of
    from types import SimpleNamespace
    values = {"a": b"ab", "b": b"ba", "c": b"ba", "d": b"ab"}
    reader = lambda ref: values[ref.read_ref]
    with TimelineSpool(tmp_path, encode, decode) as work:
        for i, (oid, expected) in enumerate(zip(values, [None, None, "b", "a"])):
            ref = ContentRef("part", "content", 2, 2, "collision", oid)
            result = SimpleNamespace(content_hash="collision", content_ref=ref, occurrence_id=oid)
            assert duplicate_of(work, "cid", result, reader, reader, i, 0) == expected


def test_metadata_phases_do_not_unpack_protocol_histories(tmp_path, monkeypatch):
    original = TimelineSpool.phase
    seen = []
    def checked(work, name, action):
        if name not in {"triggers", "threads", "chronological"}:
            return original(work, name, action)
        seen.append(name)
        with monkeypatch.context() as patch:
            patch.setattr(work, "steps", lambda: pytest.fail("Full step scan for metadata"))
            patch.setattr(work, "step", lambda *_: pytest.fail("Unexpected full step lookup"))
            return original(work, name, action)
    monkeypatch.setattr(TimelineSpool, "phase", checked)
    compare(tmp_path, cumulative_steps(8))
    assert seen == ["triggers", "threads", "chronological"]


@pytest.mark.parametrize("bad_id", [{"id": "x"}, ["x"], True, 1, ""])
def test_invalid_tool_ids_never_form_a_pair_or_break_history_index(tmp_path, bad_id):
    options = {"client": "claude", "version": "2.1.280", "headers": cc_headers("s", "actor")}
    steps = [make_step(1, response=tool_response(bad_id), **options),
             make_step(2, messages=tool_history(call_id=bad_id), **options)]
    parsed = next(p for p in steps[0].parsed.parts if p.kind == "tool_call")
    assert to_dict(parsed.payload["call_id"]) == bad_id
    pairing = reference(steps).pairing
    assert pairing.calls[0].call_id is None and pairing.results[0].call_id is None
    assert pairing.results[0].pairing_state == "unmatched"
    compare(tmp_path, steps)
