# feature_ids: PRO-03, PRO-04
"""Versioned known sets, based on repository protocol references.

Only this module declares protocol vocabulary. Arbitrary tool names, schemas,
and user payloads are not protocol vocabulary and are never recursively scanned.
"""
KNOWN_SET_VERSION = "2026-12-20.1"

REQUEST_FIELDS = {
    "messages": frozenset("model messages system tools tool_choice max_tokens stream metadata stop_sequences temperature top_p top_k thinking output_config service_tier container context_management cache_control betas".split()),
    "chat": frozenset("model messages tools tool_choice functions function_call stream stream_options max_tokens max_completion_tokens temperature top_p n stop presence_penalty frequency_penalty logit_bias logprobs top_logprobs user seed response_format parallel_tool_calls service_tier store metadata modalities audio prediction reasoning_effort prompt_cache_key prompt_cache_retention safety_identifier verbosity web_search_options".split()),
    "responses": frozenset("model input instructions tools tool_choice parallel_tool_calls reasoning store stream stream_options include prompt_cache_key prompt_cache_retention previous_response_id conversation metadata text truncation max_output_tokens max_tool_calls temperature top_p service_tier background safety_identifier user client_metadata context_management prompt".split()),
}
DIALECT_PARAMETERS = frozenset("thinking enable_thinking thinking_budget preserve_thinking clear_thinking reasoning_split reasoning tool_stream separate_reasoning dsh_plugin_packages dsh_session_log".split())

FIELDS = {
    "message_count": frozenset({"input_tokens"}),
    "message": frozenset("id type role content name tool_call_id tool_calls function_call refusal audio annotations status cache_control".split()),
    "block": frozenset("type id text thinking signature data source cache_control citations tool_use_id content is_error name input caller encrypted_content refusal annotations image_url input_audio audio_url file file_id filename detail media_type mime_type url duration size".split()),
    "tool": frozenset("type name namespace description input_schema parameters function custom strict cache_control defer_loading allowed_domains blocked_domains max_uses location server_label server_url require_approval headers authorization tools filters search_context_size user_location computer_width computer_height display_width_px display_height_px display_number environment container format".split()),
    "call": frozenset("index id type function custom name namespace arguments input".split()),
    "function": frozenset("name namespace arguments description parameters strict".split()),
    "item": frozenset("type id status role phase metadata internal_chat_message_metadata_passthrough content summary encrypted_content name namespace call_id arguments input output error server_label action queries results code container_id result tools approval_request_id reason".split()),
    "part": frozenset("type text annotations logprobs refusal image_url file_id detail filename file_data file_url image video audio data format url mime_type media_type signature encrypted_content source cache_control citations".split()),
    "messages_response": frozenset("id type role model content stop_reason stop_sequence usage container context_management".split()),
    "chat_response": frozenset("id object created model choices usage service_tier system_fingerprint error obfuscation".split()),
    "responses_response": frozenset("id object access_programs frequency_penalty image input_transformations moderation presence_penalty tool_usage top_logprobs created_at completed_at status error incomplete_details output usage model background instructions max_output_tokens max_tool_calls parallel_tool_calls previous_response_id conversation reasoning store temperature text tool_choice tools top_p truncation metadata service_tier safety_identifier user prompt_cache_key prompt_cache_retention".split()),
    "choice": frozenset("index delta message finish_reason native_finish_reason logprobs usage".split()),
    "message_event": frozenset("type index message_index message content_block delta usage error".split()),
    "message_delta": frozenset("type text thinking signature partial_json stop_reason stop_sequence citation".split()),
    "response_event": frozenset("type sequence_number response response_id metadata logprobs safety_buffering item output_index item_id call_id content_index summary_index part delta text arguments input refusal name error code message param obfuscation".split()),
    "error": frozenset("type code message param".split()),
    "source": frozenset("type media_type data url file_id".split()),
    "reasoning_detail": frozenset("type id index format text summary data signature".split()),
}
TEXT_TYPES = frozenset({"text", "input_text", "output_text", "summary_text", "reasoning_text"})
MEDIA_TYPES = frozenset("image image_url input_image input_audio audio audio_url output_audio video input_video file input_file document image_generation_call".split())
CALL_TYPES = frozenset("tool_use server_tool_use function_call custom_tool_call mcp_call computer_call local_shell_call shell_call apply_patch_call web_search_call file_search_call code_interpreter_call".split())
RESULT_TYPES = frozenset("tool_result function_call_output custom_tool_call_output computer_call_output local_shell_call_output shell_call_output apply_patch_call_output mcp_approval_response web_search_tool_result web_fetch_tool_result code_execution_tool_result bash_code_execution_tool_result text_editor_code_execution_tool_result tool_search_tool_result".split())
RECOGNIZED_OTHER = frozenset("mcp_list_tools mcp_approval_request compaction refusal tool_search_output".split())
MESSAGES_EVENTS = frozenset("message_start content_block_start content_block_delta content_block_stop message_delta message_stop ping error".split())
RESPONSES_EVENTS = frozenset({
    "error", "response.created", "response.in_progress", "response.queued", "response.completed",
    "response.failed", "response.incomplete", "response.output_item.added", "response.output_item.done",
    "response.content_part.added", "response.content_part.done", "response.output_text.delta",
    "response.output_text.done", "response.output_text.annotation.added", "response.refusal.delta",
    "response.refusal.done", "response.function_call_arguments.delta", "response.function_call_arguments.done",
    "response.custom_tool_call_input.delta", "response.custom_tool_call_input.done",
    "response.reasoning_summary_part.added", "response.reasoning_summary_part.done",
    "response.reasoning_summary_text.delta", "response.reasoning_summary_text.done",
    "response.reasoning_text.delta", "response.reasoning_text.done", "response.metadata",
    "response.audio.delta", "response.audio.done", "response.audio_transcript.delta",
    "response.audio_transcript.done", "response.image_generation_call.partial_image",
    "response.image_generation_call.completed", "response.mcp_call.arguments.delta",
    "response.mcp_call.arguments.done", "response.mcp_call.failed", "response.mcp_call.completed",
    "response.mcp_call.in_progress", "response.mcp_list_tools.in_progress",
    "response.mcp_list_tools.completed", "response.mcp_list_tools.failed",
    "response.web_search_call.in_progress", "response.web_search_call.searching", "response.web_search_call.completed",
    "response.file_search_call.in_progress", "response.file_search_call.searching", "response.file_search_call.completed",
    "response.code_interpreter_call.in_progress", "response.code_interpreter_call.interpreting",
    "response.code_interpreter_call.completed", "response.code_interpreter_call_code.delta",
    "response.code_interpreter_call_code.done",
})
BETA_FEATURES = frozenset("prompt-caching-2024-07-31 computer-use-2024-10-22 computer-use-2025-01-24 token-counting-2024-11-01 interleaved-thinking-2025-05-14 fine-grained-tool-streaming-2025-05-14 oauth-2025-04-20 claude-code-20250219 context-1m-2025-08-07 context-management-2025-06-27 advanced-tool-use-2025-11-20 effort-2025-11-24 thinking-token-count-2026-05-13 mid-conversation-tool-changes-2026-07-01".split())
CLIENT_HEADERS = frozenset("user-agent x-claude-code-session-id x-claude-code-agent-id x-claude-code-parent-agent-id session-id thread-id x-codex-turn-metadata x-openai-subagent x-opencode-session x-opencode-session-id x-opencode-parent-session-id x-parent-session-id x-session-id x-opencode-project x-opencode-client x-deepseek-harness-session-id x-deepseek-harness-parent-session-id x-deepseek-harness-user-id x-deepseek-harness-compact".split())
BUILTIN_TOOLS = frozenset("Bash Read Write Edit MultiEdit Glob Grep LS Task Agent TaskCreate TaskGet TaskUpdate TaskOutput TaskStop CronCreate CronDelete ReportFindings TodoWrite AskUserQuestion ExitPlanMode EnterPlanMode WebFetch WebSearch NotebookEdit Skill ToolSearch SendMessage TeamCreate TeamDelete ScheduleWakeup PowerShell Artifact Monitor".split())
SECURITY_HINTS = ("security monitor", "you are a security")


def fields_for(context, profile, *, full_chat=None):
    result = FIELDS.get(context, frozenset())
    if context == "message":
        result = result | frozenset(profile.reasoning_fields)
    if full_chat is None:
        return result
    # These non-streaming fields echo existing facts. Neither is evidence
    # for a new identity or a different termination reason.
    if context == "chat_response" and profile.provider == "zhipu":
        echo = full_chat.get("request_id")
        if isinstance(echo, str) and echo.strip() and echo.isprintable() and echo == full_chat.get("id"):
            result = result | {"request_id"}
    if context == "choice" and profile.provider == "opencode":
        message = full_chat.get("message")
        if (full_chat.get("finish_reason") in ("stop", "length") and full_chat.get("stop_reason") is None
                and isinstance(message, dict) and isinstance(message.get("reasoning"), str)):
            result = result | {"stop_reason"}
    return result


def request_fields(protocol, profile):
    standard = REQUEST_FIELDS.get(protocol, frozenset())
    return standard | DIALECT_PARAMETERS if profile.provider is not None else standard
