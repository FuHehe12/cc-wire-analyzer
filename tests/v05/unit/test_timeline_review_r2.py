"""Synthetic wire counterexamples, with independently stated turn boundaries.

The cases model multi-step Claude reminders and DeepSeek Chat loops as semantic
regressions, not a real-client accuracy measurement.
"""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from test_timeline import make_step, reply, cc_headers
from test_timeline_review import run, loop, turn_ids
from test_protocol import exchange
from support.protocol_samples import event
from ccwa.protocol.service import parse_exchange


REMINDER = "<system-reminder>Fixture reminder.</system-reminder>"


def changed_loop(*, compact=False, human=False, numeric=False, duplicate=False, reminder=None):
    messages, steps = [{"role": "user", "content": "inspect fixture"}], []
    for number in range(7):
        if compact and number == 3:
            messages = [{"role": "user", "content": "Fixture summary"},
                        {"role": "assistant", "content": "Recorded history was condensed."}, *messages[-2:]]
        if reminder and number == 3:
            messages[-1]["content"].append({"type": "text", "text": reminder})
        if human and number == 3:
            messages[-1]["content"].append({"type": "text", "text": REMINDER + "Now inspect my other fixture." + REMINDER})
        call = {"type": "tool_use", "id": f"call-{number}", "name": "Read",
                "input": {"count": 1.0 if numeric else number, "nested": [1.0, {"flag": True}]}}
        response = reply("done") if number == 6 else reply("") | {"content": [call], "stop_reason": "tool_use"}
        step = make_step(number+1, messages=deepcopy(messages), response=response, client="claude", version="2.1.280",
                         headers=cc_headers(), system="You are Claude Code.")
        steps.append(step)
        if duplicate and number == 2:
            # Same recorded response in another branch: a shared session/call ID
            # must not pick the closest request as the parent turn.
            steps.append(make_step(100, messages=[{"role": "user", "content": "another task"}],
                response=response, client="claude", version="2.1.280", headers=cc_headers(),
                started=replace(step.started, mono_ns=step.started.mono_ns+1, utc_us=step.started.utc_us+1)))
        echoed = deepcopy(response["content"])
        if numeric and number != 6:
            echoed[0]["input"] = {"count": 1, "nested": [1, {"flag": True}]}
        messages.extend([{"role": "assistant", "content": echoed},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call["id"], "content": str(number)}]}])
    return steps


def chat_loop(*, omit_reasoning=True, mismatch=False):
    messages, steps = [{"role": "user", "content": "inspect fixture"}], []
    for number in range(5):
        call = {"id": f"call-{number}", "type": "function", "function": {"name": "Read", "arguments": json.dumps({"path": str(number)})}}
        assistant = {"role": "assistant", "content": None, "reasoning_content": f"thinking {number}", "tool_calls": [call]}
        headers = (("x-deepseek-harness-session-id", "fixture"),)
        step = make_step(number+1, protocol="chat", client="dsh", version="0.1.5-rc.2",
            headers=headers, messages=deepcopy(messages))
        frames = [event({"id": f"response-{number}", "choices": [{"index": 0, "delta": delta, "finish_reason": None}]})
                  for delta in ({"role": "assistant", "reasoning_content": assistant["reasoning_content"]},
                                {"tool_calls": [{"index": 0, **call}]} )]
        frames.extend([event({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}), b"data: [DONE]\n\n"])
        wire = exchange("chat", request={"model": "m", "messages": deepcopy(messages), "stream": True},
                        response=b"".join(frames), stream=True, upstream="https://api.deepseek.com")
        steps.append(replace(step, parsed=parse_exchange(replace(wire, exchange_key=step.parsed.exchange_key, request_headers=headers))))
        echoed = deepcopy(assistant)
        if omit_reasoning:
            echoed.pop("reasoning_content")
        if mismatch and number == 0:
            echoed["tool_calls"][0]["function"]["arguments"] = '{"path":"different"}'
        messages.extend([echoed, {"role": "tool", "tool_call_id": call["id"], "content": str(number)}])
    return steps


def test_reminders_around_real_input_do_not_swallow_new_turn(run):
    rows = run(changed_loop(human=True))
    assert all(row["turn"] for row in rows)
    assert len(turn_ids(rows)) == 2
    assert rows[2]["turn"]["turn_id"] != rows[3]["turn"]["turn_id"]
    assert rows[3]["turn"]["origin"] == "human"


@pytest.mark.parametrize("initial", [
    [{"type": "text", "text": REMINDER}, {"type": "text", "text": "[SUGGESTION MODE: Suggest what the user might naturally type next]"}],
    REMINDER + "[SUGGESTION MODE: Suggest what the user might naturally type next]" + REMINDER,
])
def test_suggestion_with_reminder_is_consistently_machine_and_auxiliary(run, initial):
    rows = run(loop(initial=initial, size=3))
    assert rows[0]["classification"]["kind"] == "self_prompt"
    assert rows[0]["turn"]["origin"] == "machine"


def test_json_equal_numeric_arguments_keep_one_complete_loop(run):
    rows = run(changed_loop(numeric=True))
    assert all(row["turn"] for row in rows) and len(turn_ids(rows)) == 1
    assert all(row["context"]["reason"] is None for row in rows[1:])


@pytest.mark.parametrize("shape", ["compact", "omitted_reasoning"])
def test_exact_paired_tool_result_can_continue_turn_across_context_break(run, shape):
    steps = changed_loop(compact=True) if shape == "compact" else chat_loop()
    rows = run(steps)
    assert all(row["turn"] for row in rows) and len(turn_ids(rows)) == 1
    broken = rows[3] if shape == "compact" else rows[1]
    assert broken["context"]["reason"] == "context_break"
    assert broken["context"]["predecessors"] == []
    assert broken["context"]["relations"] == []
    assert "tool_result_continuation" in broken["turn"]["coverage"]


def test_shared_session_duplicate_call_does_not_prove_turn_after_compaction(run):
    rows = run(changed_loop(compact=True, duplicate=True))
    assert rows[4]["context"]["reason"] == "context_break"
    assert rows[4]["turn"] is None


def test_result_id_alone_does_not_prove_turn_if_echoed_call_changed(run):
    rows = run(chat_loop(mismatch=True))
    assert rows[1]["context"]["reason"] == "context_break"
    assert rows[1]["turn"] is None


def test_two_error_only_attempts_do_not_become_context_predecessors(run):
    attempts = []
    for number in (1, 2):
        failed = make_step(number, response={"type": "error", "error": {"type": "overloaded_error", "message": "fixture"}},
                           client="claude", version="2.1.280", system="You are Claude Code.")
        attempts.append(replace(failed, status="upstream_error"))
    rows = run([*attempts, *loop(headers=(), start=10, size=3, initial="hello")])
    assert all(row["turn"] for row in rows) and len(turn_ids(rows)) == 1
    assert rows[2]["context"]["reason"] == "initial_input"
    assert not rows[2]["context"]["predecessors"]


def test_unidentified_client_does_not_gain_claude_injection_rules(run):
    rows = run([replace(step, client="unknown", client_version=None) for step in loop(reminder=True, size=3)])
    assert all(row["classification"]["kind"] == "other" for row in rows)
    assert len(turn_ids(rows)) == 3
    latest = run([replace(step, client_version="2.1.334") for step in loop(reminder=True, size=3)])
    assert len(turn_ids(latest)) == 1


@pytest.mark.parametrize("middle", [
    "<system-reminder>unfinished",
    "<system-reminder>outer<system-reminder>inner</system-reminder>human</system-reminder>",
    REMINDER + "a literal </system-reminder> is human text" + REMINDER,
])
def test_incomplete_nested_or_literal_reminders_are_not_erased(run, middle):
    rows = run(loop(initial=middle, size=3))
    assert all(row["turn"] for row in rows) and len(turn_ids(rows)) == 1
    assert rows[0]["turn"]["origin"] == "unknown"
    assert rows[0]["turn"]["origin_basis"] == "ambiguous_client_wrapper"


@pytest.mark.parametrize("extra", ["human", "media", "second_turn"])
def test_tool_continuation_does_not_hide_new_input_or_mix_turns(run, extra):
    headers = cc_headers()
    calls = [{"type": "tool_use", "id": name, "name": "Read", "input": {"path": name}} for name in ("one", "two")]
    steps = []
    for index, call in enumerate(calls):
        steps.append(make_step(index+1, messages=[{"role": "user", "content": f"task {index}"}],
            response=reply("") | {"content": [call], "stop_reason": "tool_use"},
            headers=headers, client="claude", version="2.1.280"))
    used = calls if extra == "second_turn" else calls[:1]
    results = [{"type": "tool_result", "tool_use_id": call["id"], "content": "fixture"} for call in used]
    if extra == "human":
        results.append({"type": "text", "text": "new human instruction"})
    if extra == "media":
        results.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "YQ=="}})
    final = make_step(3, messages=[{"role": "user", "content": "condensed history"},
        {"role": "assistant", "content": used}, {"role": "user", "content": results}],
        headers=headers, client="claude", version="2.1.280")
    rows = run([*steps, final])
    assert rows[-1]["context"]["reason"] == "context_break"
    if extra == "human":
        assert rows[-1]["turn"] is not None and len(turn_ids(rows)) == 3
        assert rows[-1]["turn"]["origin"] == "human"
    else:
        assert rows[-1]["turn"] is None


def test_failed_attempt_with_complete_model_output_keeps_ambiguous_evidence(run):
    failed = replace(loop(headers=(), size=3)[0], status="network_error", ended=None)
    rows = run([failed, *loop(headers=(), start=10, size=3)])
    assert rows[0]["turn"]["turn_id"] == rows[1]["turn"]["turn_id"]
    assert rows[2]["context"]["reason"] == "ambiguous_history"
    assert rows[2]["turn"] is None  # Neither complete duplicate output is chosen.


@pytest.mark.parametrize("shape", ["compact", "omitted_reasoning", "numeric", "human"])
def test_r2_disk_projection_matches_complete_pure_evidence(tmp_path, shape):
    from test_timeline_indexed import compare
    steps = chat_loop() if shape == "omitted_reasoning" else changed_loop(**{shape: True})
    compare(tmp_path, steps)


@pytest.mark.parametrize("value", [True, "1", 1.01])
def test_json_numeric_normalization_never_conflates_bool_string_or_fraction(run, value):
    call = {"type": "tool_use", "id": "one", "name": "Read", "input": {"count": 1.0}}
    first = make_step(1, response=reply("") | {"content": [call], "stop_reason": "tool_use"}, headers=cc_headers())
    changed = deepcopy(call)
    changed["input"]["count"] = value
    second = make_step(2, messages=[{"role": "user", "content": "hello"},
        {"role": "assistant", "content": [changed]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "one", "content": "fixture"}]}], headers=cc_headers())
    rows = run([first, second])
    assert rows[1]["context"]["reason"] == "context_break"
    assert rows[1]["turn"] is None


@pytest.mark.parametrize("quoted", ['\x60<system-reminder>\x60', '"</system-reminder>"', '“<system-reminder>”', '「</system-reminder>」'])
def test_quoted_tags_inside_reminder_do_not_restart_turn(run, quoted):
    reminder = f"<system-reminder>\nThe literal {quoted} is part of this message.\n</system-reminder>"
    rows = run(changed_loop(reminder=reminder))
    assert all(row["turn"] for row in rows) and len(turn_ids(rows)) == 1
    assert rows[0]["turn"]["origin"] == "human"
    assert rows[3]["turn"]["input_refs"] == rows[0]["turn"]["input_refs"]


def test_quoted_tag_in_reminder_never_absorbs_following_human_input(run):
    reminder = '<system-reminder>Use "<system-reminder>" here.</system-reminder>'
    rows = run(changed_loop(reminder=reminder + "new instruction" + REMINDER))
    assert len(turn_ids(rows)) == 2 and rows[3]["turn"]["origin"] == "human"


@pytest.mark.parametrize("sent,returned,keep", [
    (9007199254740993, 9007199254740992, True),
    (-9007199254740993, -9007199254740992, True),
    (1000000000000000128, 1000000000000000100, True),
    (9007199254740993, 9007199254740994, False),
    (9007199254740992, 9007199254740993, False),
    (9007199254740993, "9007199254740992", False),
    (10**400, 0, False),
])
def test_large_argument_echo_keeps_only_proven_turn_not_exact_history(run, sent, returned, keep):
    messages = [{"role": "user", "content": "read"}]
    call = {"type": "tool_use", "id": "one", "name": "Read", "input": {"nested": [sent, True]}}
    options = dict(headers=cc_headers(), client="claude", version="2.1.280")
    first = make_step(1, messages=messages, response=reply("") | {"content": [call], "stop_reason": "tool_use"}, **options)
    second = make_step(2, messages=messages + [
        {"role": "assistant", "content": [call | {"input": {"nested": [returned, True]}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "one", "content": "ok"}]}], **options)
    rows = run([first, second])
    assert rows[1]["context"]["reason"] == "context_break"
    assert rows[1]["context"]["predecessors"] == []
    if keep:
        assert rows[1]["turn"]["turn_id"] == rows[0]["turn"]["turn_id"]
        assert "tool_result_continuation" in rows[1]["turn"]["coverage"]
    else:
        assert rows[1]["turn"] is None
