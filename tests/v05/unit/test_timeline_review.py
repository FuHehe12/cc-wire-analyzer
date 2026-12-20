"""Annotated multi-step tool loops.

Both engines must satisfy the same independent turn/call expectations.
"""
from dataclasses import replace
import json

import pytest

from ccwa.protocol.service import parse_exchange
from ccwa.protocol.types import to_dict
from ccwa.store.timeline_spool import TimelineSpool
from ccwa.timeline.codec import encode, decode
from ccwa.timeline.content import reader_for
from ccwa.timeline.indexed import rebuild as indexed, projection
from ccwa.timeline.service import rebuild
from support.protocol_samples import event
from test_protocol import exchange
from test_timeline import make_step, reply, cc_headers


@pytest.mark.parametrize("client,agent,version,title", [
    ("opencode","opencode/latest/2.0.15/cli","2.0.15","You are a title generator. You output ONLY a thread title. Nothing else."),
    ("opencode","opencode/latest/2.6.1/cli","2.6.1","You name conversations so the user can find them later in a list of past sessions.\n\nUse a short title."),
    ("dsh","deepseek-harness/0.1.5-rc.2 (+https://github.com/deepseek-ai/deepseek-harness)","0.1.5-rc.2","Create a concise title for an AI coding-assistant session from the supplied human messages."),
])
def test_recorded_client_version_and_explicit_title_shape(run, client, agent, version, title, monkeypatch):
    from ccwa.query.timeline_projection import step_from_record
    step = make_step(300,protocol='chat',client=client,headers=[('User-Agent',agent)],messages=[{'role':'system','content':title},{'role':'user','content':'fixture task'}])
    record = {'run_id':'run','events':[],'client_hint':client,'source_id':step.source_id,'line_id':'line',
        'upstream_safe':'https://synthetic.invalid','request_target_safe':step.path,'day':step.day,
        'started_mono_ns':0,'started_utc_us':1,'capture_state':'complete','transport_end':'normal','status_code':200}
    with monkeypatch.context() as patch:
        patch.setattr(type(step.parsed), "to_dict", lambda *_: pytest.fail("expanded protocol to read status"))
        restored = step_from_record(record,step.parsed)
    assert restored.status == "ok"
    assert restored.client_version == version
    item = run([restored])[0]
    assert item['classification']['kind'] == 'title' and item['turn'] is None
    unknown = run([replace(restored,client_version=None)])[0]
    assert unknown['classification']['kind'] == 'other'


@pytest.mark.parametrize("blank_reasoning", [False, True])
def test_real_chat_scalar_field_order_and_empty_deltas_preserve_tool_loop(run, blank_reasoning):
    messages, steps = [{"role":"user","content":"inspect fixtures"}], []
    for index in range(9):
        thinking = "" if blank_reasoning else f"reasoning {index}"
        text = "" if index%2 == 0 else f"reading item {index}"
        call = {"id":f"call-{index}","type":"function","function":{"name":"read","arguments":json.dumps({"path":f"fixture-{index}"})}}
        frames = [event({"id":"reply", "choices":[{"index":0,"delta":value,"finish_reason":None}]}) for value in (
            {"role":"assistant","reasoning_content":thinking}, {"tool_calls":[{"index":0,**call}]}, {"content":text})]
        frames += [event({"id":"reply","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}), b"data: [DONE]\n\n"]
        step = make_step(100+index,protocol="chat",client="opencode",version="2.0.15",messages=list(messages))
        wire = exchange("chat",request={"model":"m","messages":list(messages),"stream":True},response=b"".join(frames),stream=True)
        step = replace(step,parsed=parse_exchange(replace(wire,exchange_key=step.parsed.exchange_key)))
        steps.append(step)
        assistant = {"role":"assistant","tool_calls":[call]}
        if text: assistant['content'] = text
        if thinking: assistant['reasoning_content'] = thinking
        messages.extend([assistant,{"role":"tool","tool_call_id":call['id'],"content":f"result {index}"}])
    values = run(steps)
    assert len({v['turn']['turn_id'] for v in values if v['turn']}) == 1
    assert all(v['turn'] is not None for v in values)
    assert all(v['context']['reason'] is None for v in values[1:])


@pytest.fixture(params=("pure", "indexed"))
def run(request, tmp_path):
    def execute(steps):
        if request.param == "pure":
            result = rebuild(steps)
            return [dict(step_id=step.step_id,
                turn=next((to_dict(t) for t in result.turns if step.step_id in t.step_ids), None),
                classification=to_dict(result.classifications[step.step_id]),
                context=to_dict(result.contexts[step.step_id]),
                results=[to_dict(r) for r in result.pairing.results if r.step_id == step.step_id]) for step in steps]
        with TimelineSpool(tmp_path, encode, decode) as work:
            for step in steps:
                work.add_step(step)
            indexed(work, reader_for(steps))
            return [projection(work, step) for step in steps]
    return execute


def loop(*, initial="inspect fixture", reminder=False, spaced=False, headers=None,
         start=1, size=9, system="You are Claude Code."):
    messages, steps = [{"role": "user", "content": initial}], []
    for index in range(size):
        call = {"type": "tool_use", "id": f"call-{index}", "name": "Read", "input": {"path": f"fixture-{index}"}}
        response = reply("done") if index == size-1 else reply("") | {"content": [call], "stop_reason": "tool_use"}
        step = make_step(start+index, messages=list(messages), response=response, client="claude", version="2.1.280",
                         headers=cc_headers() if headers is None else headers, system=system)
        if spaced and index < size-1:
            frames = [
                {"type": "message_start", "message": {"id": f"msg-{index}", "type": "message", "role": "assistant", "model": "m", "content": []}},
                {"type": "content_block_start", "index": 0, "content_block": call | {"input": {}}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": json.dumps(call["input"])}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}, {"type": "message_stop"}]
            wire = exchange(request={"model": "m", "max_tokens": 64, "system": system, "messages": list(messages)},
                response=b"".join(event(value, value["type"]) for value in frames), stream=True)
            step = replace(step, parsed=parse_exchange(replace(wire, exchange_key=step.parsed.exchange_key)))
        steps.append(step)
        messages.append({"role": "assistant", "content": response["content"]})
        result = [{"type": "tool_result", "tool_use_id": call["id"], "content": f"fixture result {index}"}]
        if reminder:
            result.append({"type": "text", "text": "<system-reminder>Tool context reminder.</system-reminder>"})
        messages.append({"role": "user", "content": result})
    return steps


def turn_ids(rows):
    return {row["turn"]["turn_id"] for row in rows if row["turn"]}


@pytest.mark.parametrize("prefix", ("[SYSTEM NOTIFICATION task finished]", "The user stepped away"))
def test_mixed_machine_and_human_blocks_remain_human(run, prefix):
    rows = run(loop(initial=[{"type": "text", "text": prefix}, {"type": "text", "text": "Now inspect my fixture."}]))
    assert len(turn_ids(rows)) == 1 and all(row["turn"] for row in rows)
    assert rows[0]["turn"]["origin"] == "human"
    assert rows[0]["classification"]["kind"] != "self_prompt"


def test_claude_compact_instruction_must_end_the_current_message(run):
    summary = ("CRITICAL: Respond with TEXT ONLY. Do NOT call any tools.\n\n"
               "Your task is to create a detailed summary of the conversation so far, paying close attention to the user's explicit requests.\n"
               "Respond with plain text only — an <analysis> block followed by a <summary> block. "
               "Tool calls will be rejected and you will fail the task.")
    tool = {"type": "tool_result", "tool_use_id": "read", "content": "fixture"}
    text = {"type": "text", "text": summary}
    for current in (summary, [tool, text]):
        row = run([make_step(31, client="claude_code", version="2.1.334", tools=[{"name": "Read", "input_schema": {}}],
                             messages=[{"role": "user", "content": current}])])[0]
        assert row["turn"] is None and row["classification"]["kind"] == "compact"
        assert row["classification"]["evidence"][-1]["source_refs"]
    for current in (summary.splitlines()[0], [text, {"type": "text", "text": "Explain this."}],
                    [{"type": "text", "text": "Explain this."}, text], [tool | {"content": summary}]):
        row = run([make_step(32, client="claude_code", version="2.1.334", messages=[
            {"role": "user", "content": summary}, {"role": "assistant", "content": "history"},
            {"role": "user", "content": current}])])[0]
        assert row["classification"]["kind"] != "compact"
    assert run([make_step(33, client="claude_code", messages=[{"role": "user", "content": summary}])])[0]["classification"]["kind"] == "other"


def test_claude_auto_resume_only_when_no_fresh_instruction(run):
    resume = ("This session is being continued from a previous conversation that ran out of context. "
              "The summary below covers the earlier portion of the conversation.\n\n"
              "<system-reminder>Read</system-reminder>\nContinue reading. "
              "Pick up the last task as if the break never happened.")
    for blocks, expected in (([resume], "machine"), ([resume, "Read this file."], "human"), ([resume[:130]], "human")):
        step = loop(initial=[{"type": "text", "text": text} for text in blocks], size=1)[0]
        assert run([step])[0]["turn"]["origin"] == expected


def test_opencode_midnight_notice_after_tool_does_not_start_a_turn(run):
    from support.protocol_samples import complete_body
    notice = "<system-update>\nToday's date is now: Sun Dec 20 2026\n</system-update>"
    question = {"role": "user", "content": "Inspect this file."}
    call = {"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
    assistant = {"role": "assistant", "tool_calls": [call]}
    reply = complete_body("chat") | {"choices": [{"index": 0, "message": assistant, "finish_reason": "tool_calls"}]}
    messages = [question, assistant, {"role": "tool", "tool_call_id": "c1", "content": "fixture"}]

    def chat(index, history, **kwargs):
        return make_step(index, protocol="chat", client="opencode", version="2.6.1", messages=history,
                         headers=[("x-opencode-session-id", "one")], **kwargs)

    first = chat(1, [question], response=reply)
    second = chat(2, messages + [{"role": "user", "content": notice}])
    rows = run([first, second])
    assert rows[1]["context"]["reason"] is None
    assert all(r["turn"] for r in rows) and len(turn_ids(rows)) == 1
    assert rows[0]["turn"]["origin"] == "human"
    assert len(turn_ids(run([first, replace(second, client_version=None)]))) == 2
    assert run([chat(3, [{"role": "user", "content": notice}])])[0]["turn"]["origin"] == "human"
    for text in (notice + " Read more.", "Explain " + notice, notice[:-3], notice.replace("Dec", "text")):
        mixed = chat(2, messages + [{"role": "user", "content": text}])
        assert len(turn_ids(run([first, mixed]))) == 2


def test_dsh_notices_and_separate_session_reminders(run):
    def dsh(messages, version="0.3.0-rc.4"):
        return make_step(35, protocol="chat", client="dsh", version=version,
                         messages=[{"role": "user", "content": value} for value in messages])

    note = "<system-reminder>\nThe following information describes your current session:\nlocal\n</system-reminder>"
    skill = "<system-reminder>\nThe available skill catalog changed. This complete catalog is empty.\n</system-reminder>"
    step = dsh(["Read this file.", note, skill])
    turn = run([step])[0]["turn"]
    first = next(p for p in step.parsed.parts if p.source_refs[0].json_pointer == "/messages/0/content")
    assert turn["origin"] == "human" and turn["input_refs"] == [{"type": "part", "id": first.part_id}]
    notice = "Background subagent check-local finished and will do no further work unless you send it more."
    blocks = [{"type": "text", "text": value} for value in [notice, "Its closing message:", "Done."]]
    assert run([dsh([blocks])])[0]["turn"]["origin"] == "machine"
    assert run([dsh([blocks], None)])[0]["turn"]["origin"] == "unknown"
    for value in (notice, note[:-5], note + " my instruction", "<system-reminder>literal</system-reminder>"):
        assert run([dsh([value])])[0]["turn"]["origin"] == "human"


def test_dsh_delivery_guidance_only_filtered_in_a_reported_child(run):
    guidance = ("Your final answer is delivered automatically if your parent is still online. "
                "Include supporting details. If your last action is a message to your parent, the "
                "completion notice omits your final answer; include the result and relevant evidence in that message.")
    blocks = [{"type": "text", "text": text} for text in ("Check the fixture.", guidance)]
    session = ("x-deepseek-harness-session-id", "child")
    for parent, expected in (("main", 1), ("child", 2)):
        step = make_step(36, protocol="chat", client="dsh", version="0.3.0-rc.4",
                         headers=[session, ("x-deepseek-harness-parent-session-id", parent)],
                         messages=[{"role": "user", "content": blocks}])
        assert len(run([step])[0]["turn"]["input_refs"]) == expected


def test_spaced_streamed_arguments_keep_all_nine_tool_steps_in_one_turn(run):
    rows = run(loop(spaced=True))
    assert all(row["turn"] for row in rows) and len(turn_ids(rows)) == 1
    assert all(row["context"]["reason"] is None for row in rows[1:])


def test_reminder_sidecars_do_not_open_human_turns(run):
    rows = run(loop(reminder=True))
    assert len(turn_ids(rows)) == 1 and all(row["turn"] for row in rows)
    assert len([r for row in rows for r in row["results"]]) > 0


def test_auxiliary_requests_remain_visible_outside_main_turns(run):
    steps = loop()
    title = make_step(30, system="Write a short title", client="claude", version="2.1.280", headers=cc_headers())
    count = replace(make_step(31, client="claude", version="2.1.280", headers=cc_headers()), path="/v1/messages/count_tokens")
    rows = run(steps+[title, count])
    assert len(rows) == 11 and len(turn_ids(rows)) == 1
    assert all(row["turn"] is None for row in rows[-2:])
    assert [row["classification"]["kind"] for row in rows[-2:]] == ["title", "count_tokens"]


def test_broken_context_with_new_human_input_starts_uncertain_turn(run):
    steps = loop(size=3)
    broken = make_step(20, messages=[{"role": "user", "content": "Older history not recorded"},
        {"role": "assistant", "content": "condensed answer"}, {"role": "user", "content": "New human request"}],
        response=reply("fresh reply"), headers=cc_headers(), client="claude", version="2.1.280", model="changed")
    following = make_step(21, messages=[{"role": "user", "content": "Older history not recorded"},
        {"role": "assistant", "content": "condensed answer"}, {"role": "user", "content": "New human request"},
        {"role": "assistant", "content": "fresh reply"}, {"role": "user", "content": "next request"}],
        headers=cc_headers(), client="claude", version="2.1.280", model="changed")
    rows = run(steps+[broken, following])
    assert rows[-2]["turn"] and rows[-2]["turn"]["origin"] == "human"
    assert "predecessor_unresolved" in rows[-2]["turn"]["coverage"]
    assert len(rows[-2]["turn"]["input_refs"]) == 1
    assert rows[-1]["turn"] and len(turn_ids(rows)) == 3


def test_failed_request_without_private_identity_is_one_retry_turn(run):
    failed = replace(make_step(1, messages=[{"role": "user", "content": "inspect fixture"}],
        response={"type": "error", "error": {"type": "overloaded_error", "message": "fixture"}},
        client="claude", version="2.1.280", system="You are Claude Code."), status="upstream_error")
    retry = loop(headers=(), start=10, size=3)[0]
    rows = run([failed, retry, *loop(headers=(), start=10, size=3)[1:]])
    assert rows[0]["turn"]["turn_id"] == rows[1]["turn"]["turn_id"]
    assert len(turn_ids(rows)) == 1
    assert all(row["turn"] for row in rows)
    assert all(row["context"]["reason"] is None for row in rows[2:])


def test_shared_session_call_id_prefers_unique_context_branch(run):
    first = loop(initial="branch one", start=1, size=3)
    second = loop(initial="branch two", start=10, size=3)
    rows = run(first[:1]+second[:1]+first[1:]+second[1:])
    assert all(r["pairing_state"] == "paired" for row in rows for r in row["results"])
    assert len(turn_ids(rows)) == 2


def test_reported_subagent_task_is_not_human_origin(run):
    rows = run(loop(system="x-anthropic-billing-header: cc_version=2.1.280; cc_is_subagent=true;"))
    assert len(turn_ids(rows)) == 1
    assert rows[0]["turn"]["origin"] == "machine"
    assert rows[0]["turn"]["origin_basis"] == "reported_subagent"
