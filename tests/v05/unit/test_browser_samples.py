"""HTML examples observe a few retained records without queuing history scans."""
from ccwa.query.browser_samples import sample_observations
from ccwa.query.reads import ReadService
from test_timeline_store import system, record, publish


def test_published_samples_include_real_ids_and_never_invoke_scan_reads(system, monkeypatch):
    call = {"type": "tool_use", "id": "call-1", "name": "Read", "input": {"path": "synthetic.txt"}}
    result = {"type": "tool_result", "tool_use_id": "call-1", "content": "synthetic content"}
    messages = [{"role": "user", "content": "read the synthetic file"}]
    first = record(system, request={"model": "synthetic", "messages": messages},
                   response={"type": "message", "role": "assistant", "content": [call], "stop_reason": "tool_use"})
    messages += [{"role": "assistant", "content": [call]}, {"role": "user", "content": [result]}]
    second = record(system, request={"model": "synthetic", "messages": messages})
    publish(system)
    reads = ReadService(system[0], system[2], system[1])
    def forbidden(*args, **kwargs):
        raise AssertionError("Directory examples must not execute a list scan")
    monkeypatch.setattr(reads, "read", forbidden)
    before = system[1].list_jobs()
    observations = sample_observations(reads)
    assert {row["step_id"] for row in observations["steps.list"]["data"]["items"]} == {first.step_id, second.step_id}
    assert len(observations["sessions.list"]["data"]["items"]) == 1
    assert len(observations["sources.list"]["data"]["items"]) == 1
    tools = observations["tools.list"]["data"]["items"]
    assert len(tools) == 1 and len(tools[0]["result_occurrences"]) == 1
    assert system[1].list_jobs() == before
    assert len({value["snapshot_id"] for value in observations.values()}) == 1


def test_raw_pending_samples_are_bounded_and_have_no_invented_session(system):
    handles = [record(system, session=str(i)) for i in range(7)]
    observations = sample_observations(ReadService(system[0], system[2], system[1]))
    assert [row["step_id"] for row in observations["steps.list"]["data"]["items"]] == [h.step_id for h in handles[-3:][::-1]]
    assert observations["sessions.list"]["data"]["items"] == []
    assert observations["tools.list"]["data"]["items"] == []
    assert system[1].list_jobs() == []
