"""Hand-computed counters, registered dialect evidence and security boundaries."""
from dataclasses import replace
import pytest

from ccwa.protocol.service import parse_exchange
from ccwa.protocol.types import UsageSample, OriginRef, freeze
from ccwa.protocol.dialects import DialectProfile
from ccwa.protocol.usage import normalize_usage, aggregate_cache_rate
from ccwa.protocol.tags import ThoughtTagSplitter
from support.protocol_samples import complete_body, event
from test_protocol import KEY, exchange, read, response_parts
from test_protocol_states import chat


def sample(value, mode="snapshot"):
    return UsageSample(freeze(value), OriginRef(KEY, "response"), mode)


COUNT_PATH = "/api/anthropic/v1/messages/count_tokens?beta=true"


def count_response(response, path=COUNT_PATH, status=200):
    return parse_exchange(replace(exchange(response=response, status_code=status), path=path))


@pytest.mark.parametrize("value", [0, 51, 10001])
def test_message_count_is_an_estimate_with_source_not_a_billable_reply(value):
    result = count_response({"input_tokens": value})
    assert result.coverage.state == "complete" and not result.unknowns
    assert not result.response.candidates and not result.response.termination.terminal_event_seen
    usage = result.response.usage
    estimate, = usage.raw_samples
    assert estimate.mode == "estimate" and estimate.value == {"input_tokens": value}
    assert (estimate.source_ref.direction, estimate.source_ref.json_pointer) == ("response", "/input_tokens")
    assert estimate.source_ref.raw_spans and not usage.anomalies
    assert (usage.input, usage.input_total, usage.output, usage.cache_read, usage.cache_write, usage.reasoning) == (None,) * 6
    actual = sample({"input_tokens": 12, "output_tokens": 4}, "cumulative")
    mixed = normalize_usage([actual, estimate], "messages", DialectProfile())
    assert (mixed.input, mixed.output, mixed.anomalies) == (12, 4, ())
    assert aggregate_cache_rate([usage])["records"] == 0


@pytest.mark.parametrize("body", [{}, {"input_tokens": True}, {"input_tokens": -1},
                                   {"input_tokens": "51"}, {"input_tokens": None}])
def test_invalid_message_count_is_visible(body):
    result = count_response(body)
    assert result.coverage.state == "partial"
    assert [u.reason_code for u in result.unknowns] == ["invalid_token_count"]
    assert not result.response.usage.raw_samples


def test_message_count_preserves_extensions_duplicates_and_errors():
    result = count_response(b'{"input_tokens":1,"input_tokens":3,"extra":4}')
    assert {(u.protocol_path, u.reason_code) for u in result.unknowns} == {
        ("/input_tokens", "duplicate_json_key"), ("/extra", "unknown_field")}
    assert result.response.usage.raw_samples[0].value == {"input_tokens": 3}
    for status in (200, 429):
        error = count_response({"error": {"type": "limit", "message": "busy"}, "input_tokens": 5}, status=status)
        assert error.response.errors and not error.response.usage.raw_samples
    assert not count_response({"input_tokens": 42}, status=503).response.usage.raw_samples


@pytest.mark.parametrize("path", ["/v1/messages?redirect=/v1/messages/count_tokens",
                                   "/v1/messages/count_tokens/more", "/fakev1/messages/count_tokens"])
def test_similar_paths_do_not_relabel_an_unknown_counter(path):
    result = count_response({"input_tokens": 9}, path)
    assert not result.response.usage.raw_samples
    if path.endswith("/more"):
        assert result.protocol is None and result.coverage.state == "unsupported"
    result = count_response({"type": "message", "input_tokens": 9}, path)
    assert result.protocol == "messages" and not result.response.usage.raw_samples
    assert any(u.protocol_path == "/input_tokens" for u in result.unknowns)


def test_messages_cumulative_usage_cache_total_and_missing_does_not_zero():
    usage = normalize_usage([
        sample({"input_tokens": 7, "output_tokens": 0, "cache_read_input_tokens": 11, "cache_creation_input_tokens": 13}, "cumulative"),
        sample({"output_tokens": 5}, "cumulative"), sample({"output_tokens": 9}, "cumulative")],
        "messages", DialectProfile(usage_mode="cumulative"))
    assert (usage.input, usage.input_total, usage.cache_read, usage.cache_write, usage.output) == (7, 31, 11, 13, 9)
    assert usage.reasoning is None
    incomplete = normalize_usage([sample({"input_tokens": 7})], "messages", DialectProfile())
    assert incomplete.input == 7 and incomplete.input_total is None and incomplete.output is None


@pytest.mark.parametrize("protocol,prefix,outprefix", [("chat", "prompt", "completion"), ("responses", "input", "output")])
def test_openai_total_includes_detail_and_rate_uses_sums(protocol, prefix, outprefix):
    one = normalize_usage([sample({prefix + "_tokens": 100, prefix + "_tokens_details": {"cached_tokens": 60}, outprefix + "_tokens": 20,
                                  outprefix + "_tokens_details": {"reasoning_tokens": 10}, "total_tokens": 120})], protocol, DialectProfile())
    two = normalize_usage([sample({prefix + "_tokens": 10, prefix + "_tokens_details": {"cached_tokens": 1}})], protocol, DialectProfile())
    assert (one.input, one.input_total, one.output, one.reasoning) == (40, 100, 20, 10)
    assert aggregate_cache_rate([one, two]) == {"numerator": 61, "denominator": 110, "records": 2, "rate": 61 / 110}
    assert aggregate_cache_rate([])["rate"] is None


@pytest.mark.parametrize("value,anomaly", [
    ({"prompt_tokens": 5, "prompt_tokens_details": {"cached_tokens": 9}}, "negative_derived_input"),
    ({"prompt_tokens": -1}, "invalid_counter:prompt_tokens"),
    ({"prompt_tokens": True}, "invalid_counter:prompt_tokens"),
    ({"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 99}, "total_tokens_mismatch"),
])
def test_contradictory_usage_never_clamps_or_fills(value, anomaly):
    usage = normalize_usage([sample(value)], "chat", DialectProfile())
    assert anomaly in usage.anomalies
    assert usage.input is None


def test_deepseek_aliases_and_snapshot_delta_per_field():
    p = DialectProfile(provider="deepseek")
    usage = normalize_usage([sample({"prompt_tokens": 20, "prompt_cache_hit_tokens": 12, "prompt_cache_miss_tokens": 8,
                                     "prompt_tokens_details": {"cached_tokens": 12}}),
                             sample({"completion_tokens": 1}, "delta"), sample({"completion_tokens": 3}, "delta")], "chat", p)
    assert (usage.input, usage.input_total, usage.output, usage.cache_read) == (8, 20, 4, 12)
    conflict = normalize_usage([sample({"prompt_tokens": 20, "prompt_cache_hit_tokens": 12,
                                        "prompt_tokens_details": {"cached_tokens": 3}})], "chat", p)
    assert conflict.cache_read is None and conflict.input is None and conflict.anomalies


def test_unknown_cache_write_overlap_does_not_guess_uncached():
    result = normalize_usage([sample({"prompt_tokens": 20, "prompt_tokens_details": {"cached_tokens": 4}, "cache_write_tokens": 5})],
                             "chat", DialectProfile(provider="openrouter"))
    assert result.input_total == 20 and result.input is None and result.cache_write == 5


@pytest.mark.parametrize("upstream,provider,field", [
    ("https://api.deepseek.com", "deepseek", "reasoning_content"),
    ("https://opencode.ai/zen/go/v1", "opencode", "reasoning_content"),
    ("https://opencode.ai/zen/go/v1", "opencode", "reasoning"),
    ("https://dashscope.aliyuncs.com", "qwen", "reasoning_content"),
    ("https://api.z.ai", "zhipu", "reasoning_content"),
    ("https://api.moonshot.cn", "kimi", "reasoning_content"),
    ("https://openrouter.ai", "openrouter", "reasoning"),
])
def test_registered_vendor_history_and_stream_reasoning(upstream, provider, field):
    out = chat([{"choices": [{"index": 0, "delta": {field: "思考"}}]},
                {"choices": [{"index": 0, "delta": {"content": "答案"}, "finish_reason": "stop"}]}], upstream)
    assert out.provider == provider
    assert [read(out, p.payload["content"]) for p in response_parts(out, "reasoning")] == ["思考"]
    request = {"model": "m", "messages": [{"role": "assistant", "content": "old", field: "history"}]}
    result = parse_exchange(exchange("chat", request=request, upstream=upstream))
    assert any(p.kind == "reasoning" and read(result, p.payload["content"]) == "history" for p in result.parts)


def test_go_full_chat_reasoning_and_usage_are_independent_and_domain_bound():
    response = complete_body("chat")
    response["choices"][0]["message"]["reasoning_content"] = "one thought"
    response["usage"] = {"prompt_tokens": 65, "completion_tokens": 171,
                         "completion_tokens_details": {"reasoning_tokens": 151}, "total_tokens": 236}
    result = parse_exchange(exchange("chat", response=response, upstream="https://opencode.ai/zen/go/v1"))
    assert result.coverage.state == "complete"
    assert [read(result, p.payload["content"]) for p in response_parts(result, "reasoning")] == ["one thought"]
    assert result.response.usage.reasoning == 151 and result.response.usage.output == 171
    spoof = parse_exchange(exchange("chat", response=response, upstream="https://opencode.ai.example.invalid"))
    assert spoof.provider is None and not response_parts(spoof, "reasoning")
    assert [u.reason_code for u in spoof.unknowns] == ["unknown_field"]


def test_go_short_reasoning_deltas_keep_separate_sources_and_usage():
    events = [{"choices": [{"index": 0, "delta": {"reasoning": "one "}}]},
              {"choices": [{"index": 0, "delta": {"reasoning": "two"}}]},
              {"choices": [{"index": 0, "delta": {"content": "answer"}, "finish_reason": "stop"}]},
              {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 5,
                  "completion_tokens_details": {"reasoning_tokens": 2}, "total_tokens": 25}}]
    out = chat(events, "https://opencode.ai/zen/go/v1")
    assert out.coverage.state == "complete" and out.provider == "opencode"
    assert [read(out, p.payload["content"]) for p in response_parts(out, "text")] == ["answer"]
    thought, = response_parts(out, "reasoning")
    assert thought.payload["visibility"] == "plain" and read(out, thought.payload["content"]) == "one two"
    refs = [r for r in thought.source_refs if r.content_field == "content"]
    assert [r.semantic_bytes for r in refs] == [4, 3] and len({r.event_index for r in refs}) == 2
    assert all(r.json_pointer == "/choices/0/delta/reasoning" for r in refs)
    assert out.response.usage.reasoning == 2 and out.response.usage.output == 5
    other = chat(events, "https://opencode.ai.example.invalid")
    assert other.provider is None and not response_parts(other, "reasoning")
    assert [u.reason_code for u in other.unknowns] == ["unknown_field", "unknown_field"]


def test_go_short_reasoning_rejects_non_text_and_keeps_unknown_fields():
    out = chat([{"choices": [{"index": 0, "delta": {"reasoning": {"text": "not plain"},
        "other_extension": 3, "reasoning_content": "valid"}, "finish_reason": "stop"}]}],
        "https://opencode.ai/zen/go/v1")
    assert [read(out, p.payload["content"]) for p in response_parts(out, "reasoning")] == ["valid"]
    assert {u.protocol_path: u.reason_code for u in out.unknowns} == {
        "/choices/0/delta/other_extension": "unknown_field", "/choices/0/delta/reasoning": "invalid_delta"}


def test_claude_effort_beta_is_known_without_suppressing_unknown_betas():
    headers = (("anthropic-beta", "effort-2025-11-24, unrelated-beta"),)
    result = parse_exchange(replace(exchange(), request_headers=headers))
    assert [u.reason_code for u in result.unknowns] == ["unknown_beta_feature"]
    assert parse_exchange(replace(exchange(), request_headers=(("anthropic-beta", "effort-2025-11-24"),))).coverage.state == "complete"


def test_claude_task_and_cron_tools_and_thinking_count_beta_are_known_by_exact_name():
    names = ["TaskCreate", "TaskGet", "TaskUpdate", "CronCreate", "CronDelete", "ReportFindings"]
    tools = [{"name": name, "input_schema": {"type": "object"}} for name in names]
    request = {"model": "synthetic", "max_tokens": 8, "tools": tools,
               "messages": [{"role": "user", "content": "test"}]}
    beta = "thinking-token-count-2026-05-13"
    headers = (("x-claude-code-session-id", "synthetic"), ("anthropic-beta", beta))
    sample = exchange(request=request, request_headers=headers)
    out = parse_exchange(sample)
    assert [u.preview for u in out.unknowns] == []
    assert out.coverage.state == "complete"
    assert [(tool.name, tool.source_ref.json_pointer) for tool in out.request.tools] == [
        (name, f"/tools/{i}") for i, name in enumerate(names)]
    assert parse_exchange(replace(sample, response_complete=False)).coverage.state == "partial"

    other = {"name": "TaskCreateNext", "input_schema": {"type": "object"}}
    extended = request | {"tools": tools + [other], "new_field": 3}
    mixed = parse_exchange(exchange(request=extended, request_headers=(
        headers[0], ("anthropic-beta", beta + ", " + beta + "-next"))))
    assert mixed.coverage.state == "partial"
    assert {(u.protocol_path, u.reason_code) for u in mixed.unknowns} == {
        ("/tools/6/name", "unknown_builtin_tool"), ("/new_field", "unknown_field"),
        ("/headers/anthropic-beta", "unknown_beta_feature")}
    custom = parse_exchange(exchange(request=request | {"tools": [other]}))
    assert custom.coverage.state == "complete" and custom.request.tools[0].name == other["name"]


def test_domain_spoof_and_plain_tags_never_identify_vendor():
    response = complete_body("chat")
    response["choices"][0]["message"]["content"] = "<think>literal</think> answer"
    out = parse_exchange(exchange("chat", response=response, upstream="https://api.deepseek.com.evil.invalid"))
    assert out.provider is None
    assert not response_parts(out, "reasoning")


def test_minimax_confirmed_tags_and_unverified_stream_cumulative_policy():
    response = complete_body("chat")
    response["choices"][0]["message"]["content"] = "<think>thinking</think>answer"
    out = parse_exchange(exchange("chat", response=response, upstream="https://api.minimax.io"))
    assert read(out, response_parts(out, "reasoning")[0].payload["content"]) == "thinking"
    assert read(out, response_parts(out, "text")[0].payload["content"]) == "answer"
    streamed = chat([{"choices": [{"index": 0, "delta": {"content": "A"}}]},
                     {"choices": [{"index": 0, "delta": {"content": "AB"}}]}], "https://api.minimax.io")
    assert [u.preview for u in streamed.unknowns if u.reason_code == "unverified_delta_mode"] == ["A", "AB"]
    assert not response_parts(streamed, "text")


def test_tag_splitter_all_boundaries():
    text = "before<think>中😀</think>after<think>second</think>"
    for i in range(len(text) + 1):
        parser = ThoughtTagSplitter()
        values = parser.feed(text[:i]) + parser.feed(text[i:]) + parser.finish()
        actual = {kind: "".join(text for k, text in values if k == kind) for kind in ("reasoning", "text")}
        assert actual == {"reasoning": "中😀second", "text": "beforeafter"}


@pytest.mark.parametrize("reply,verdict,severity,state", [
    ("<severity>8", "allow", 8, "complete"),
    ("<severity>70", "block", 70, "complete"),
    ("<block>yes<reason>synthetic reason", "block", None, "complete"),
    ("<block>no", "allow", None, "complete"),
    ("<severity>", None, None, "missing_verdict"),
    ("no verdict", None, None, "missing_verdict"),
])
def test_security_open_tags_and_actual_submitted_materials(reply, verdict, severity, state):
    request = {"model": "m", "system": "You are a security monitor. Rules.", "messages": [
        {"role": "user", "content": "project instructions"},
        {"role": "user", "content": '<transcript>\n{"user":"task"}\n{"Bash":"echo hello"}\n</transcript>\nJudge.'}]}
    response = complete_body("messages") | {"content": [{"type": "text", "text": reply}]}
    out = parse_exchange(exchange(request=request, response=response))
    special = out.special
    assert special is not None
    assert (special.verdict, special.severity, special.parse_state) == (verdict, severity, state)
    assert special.action == "Bash" and read(out, special.arguments) == "echo hello"
    assert {m["kind"] for m in special.sent_materials} == {"rules", "transcript", "submitted_context"}
    assert special.sent_materials[1]["entry_count"] == 2


def test_security_spoofed_body_tags_not_special():
    request = {"model": "m", "messages": [{"role": "user", "content": 'You are a security monitor. <transcript>{"Bash":"x"}</transcript>'}]}
    out = parse_exchange(exchange(request=request))
    assert out.special is None


def test_client_headers_are_reported_not_derived_identity():
    ex = replace(exchange(), request_headers=(("X-Claude-Code-Session-Id", "client-s"), ("anthropic-beta", "future-beta")))
    out = parse_exchange(ex)
    assert out.client_signals[0]["value"] == "client-s"
    assert out.client_signals[0]["reported"] is True
    assert any(u.reason_code == "unknown_beta_feature" for u in out.unknowns)
    assert "session_id" not in out.to_dict()

def test_glm_full_chat_request_id_is_an_echo_not_a_second_identity():
    response = complete_body("chat")
    response["request_id"] = response["id"]
    out = parse_exchange(exchange("chat", response=response, upstream="https://open.bigmodel.cn"))
    assert out.coverage.state == "complete" and not out.unknowns
    assert tuple(out.response.response_ids) == (response["id"],)
    assert not out.client_signals


@pytest.mark.parametrize("host,rid,ident", [
    ("open.bigmodel.cn.invalid", "answer", "answer"),
    ("opencode.ai", "answer", "answer"),
    ("open.bigmodel.cn", "another", "answer"),
    ("open.bigmodel.cn", " ", " "),
    ("open.bigmodel.cn", {"new": 1}, {"new": 1}),
    ("open.bigmodel.cn", "a\nb", "a\nb"),
])
def test_unconfirmed_chat_request_id_still_reported(host, rid, ident):
    response = complete_body("chat") | {"id": ident, "request_id": rid}
    out = parse_exchange(exchange("chat", response=response, upstream="https://" + host))
    assert any(u.protocol_path == "/request_id" for u in out.unknowns)
    assert tuple(out.response.response_ids) == ((ident,) if isinstance(ident, str) else ())


def test_go_full_chat_null_stop_reason_keeps_finish_location_and_thought():
    response = complete_body("chat")
    choice = response["choices"][0]
    choice["stop_reason"] = None
    choice["message"]["reasoning"] = "thought"
    out = parse_exchange(exchange("chat", response=response, upstream="https://opencode.ai/zen/go/v1"))
    assert out.coverage.state == "complete" and not out.unknowns
    assert [read(out, p.payload["content"]) for p in response_parts(out, "reasoning")] == ["thought"]
    end = out.response.termination
    assert end.terminal_event_seen and end.raw_reason == "stop"
    assert end.event_ref.json_pointer == "/choices/0/finish_reason"


def test_go_short_reasoning_at_token_limit_uses_length_not_stop():
    response = complete_body("chat")
    choice = response["choices"][0]
    choice.update(finish_reason="length", stop_reason=None)
    choice["message"].update(content="", reasoning="partial thought")
    out = parse_exchange(exchange("chat", response=response, upstream="https://opencode.ai/zen/go/v1"))
    assert out.coverage.state == "complete" and not out.unknowns
    assert [read(out, p.payload["content"]) for p in response_parts(out, "reasoning")] == ["partial thought"]
    end = out.response.termination
    assert end.terminal_event_seen and end.raw_reason == "length"
    assert end.event_ref.json_pointer == "/choices/0/finish_reason"


@pytest.mark.parametrize("finish,reasoning", [("tool_calls", "thought"), ("length", 47), ([], "thought")])
def test_go_unknown_stop_shape_stays_visible(finish, reasoning):
    response = complete_body("chat")
    choice = response["choices"][0]
    choice.update(finish_reason=finish, stop_reason=None)
    choice["message"]["reasoning"] = reasoning
    out = parse_exchange(exchange("chat", response=response, upstream="https://opencode.ai/zen/go/v1"))
    assert any(u.protocol_path == "/choices/0/stop_reason" for u in out.unknowns)


@pytest.mark.parametrize("host,stop,finish", [
    ("opencode.ai.invalid", None, "stop"),
    ("open.bigmodel.cn", None, "stop"),
    ("opencode.ai", "stop", "stop"),
    ("opencode.ai", None, None),
    ("opencode.ai", None, "length"),
])
def test_other_stop_fields_stay_unknown(host, stop, finish):
    response = complete_body("chat")
    response["choices"][0].update(stop_reason=stop, finish_reason=finish)
    out = parse_exchange(exchange("chat", response=response, upstream="https://" + host))
    assert any(u.protocol_path == "/choices/0/stop_reason" for u in out.unknowns)


def test_full_chat_metadata_does_not_hide_future_stream_fields():
    choice = {"index": 0, "finish_reason": "stop", "delta": {"content": "ok"}}
    glm = chat([{"id": "reply", "request_id": "reply", "choices": [choice]}], "https://open.bigmodel.cn")
    go = chat([{"choices": [choice | {"stop_reason": None}]}], "https://opencode.ai/zen/go/v1")
    assert any(u.protocol_path == "/request_id" for u in glm.unknowns)
    assert any(u.protocol_path == "/choices/0/stop_reason" for u in go.unknowns)


@pytest.mark.parametrize("kind,execution", [("tool_use", "client"), ("server_tool_use", "server")])
def test_messages_history_cache_control_belongs_to_the_tool_block(kind, execution):
    tool = {"type": kind, "id": "tool_1", "name": "read", "input": {"path": "fixture"},
            "cache_control": {"type": "ephemeral"}, "caller": {"type": "direct"}}
    request = {"model": "model", "max_tokens": 32, "messages": [{"role": "assistant", "content": [tool]}]}
    out = parse_exchange(exchange(request=request))
    assert out.coverage.state == "complete" and not out.unknowns
    part, = [p for p in out.parts if p.kind == "tool_call"]
    assert (part.payload["execution"], part.payload["call_id"], part.payload["name"]) == (execution, "tool_1", "read")
    assert read(out, part.payload["arguments"]) == '{"path":"fixture"}'
    tool["future_field"] = 1
    newer = parse_exchange(exchange(request=request))
    assert [(u.protocol_path, u.reason_code) for u in newer.unknowns] == [
        ("/messages/0/content/0/future_field", "unknown_field")]


def test_messages_duplicate_key_in_tool_block_reported_once():
    response = (b'{"type":"message","role":"assistant","stop_reason":"tool_use","content":['
                b'{"type":"tool_use","id":"tool_1","name":"first","name":"last","input":{}}]}')
    out = parse_exchange(exchange(response=response))
    assert [(u.protocol_path, u.reason_code) for u in out.unknowns] == [
        ("/content/0/name", "duplicate_json_key")]
    assert response_parts(out, "tool_call")[0].payload["name"] == "last"


def test_responses_call_keeps_unknown_item_field_once():
    response = complete_body("responses")
    response["output"] = [{"type": "function_call", "id": "item_1", "call_id": "tool_1",
                           "name": "read", "arguments": "{}", "cache_control": {"type": "ephemeral"}}]
    out = parse_exchange(exchange("responses", response=response))
    assert [(u.protocol_path, u.reason_code) for u in out.unknowns] == [
        ("/output/0/cache_control", "unknown_field")]


def test_chat_call_checks_wrapper_and_nested_function_separately():
    response = complete_body("chat")
    response["choices"][0]["message"]["tool_calls"] = [
        {"type": "function", "id": "tool_1", "cache_control": {"type": "ephemeral"},
         "function": {"name": "read", "arguments": "{}", "future_field": 42}}]
    out = parse_exchange(exchange("chat", response=response))
    assert [(u.protocol_path, u.reason_code) for u in out.unknowns] == [
        ("/choices/0/message/tool_calls/0/cache_control", "unknown_field"),
        ("/choices/0/message/tool_calls/0/function/future_field", "unknown_field")]
