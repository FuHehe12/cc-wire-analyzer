"""Independent synthetic trial truth: two clients, four sessions, three protocols.

Uses the protocol shapes in protocol_samples and existing timeline fixtures.
IDs deliberately collide across sessions; text and expectations are artificial,
not evidence of compatibility with an installed client or live provider.
"""
import json

from .protocol_samples import complete_body

CALL_ID = "trial-reused-call"
LONG_RESULT = "中😀e\u0301<&>👨‍👩‍👧‍👦🇨🇳\\\n" * 3000


def cases():
    result = []
    for client, session, protocol in (("claude", "same-a", "messages"),
            ("claude", "same-b", "messages"), ("opencode", "same-a", "chat"),
            ("opencode", "same-b", "responses")):
        key = client + "-" + session
        headers = ({"User-Agent": "claude-cli/2.1.280", "X-Claude-Code-Session-Id": session}
                   if client == "claude" else
                   {"User-Agent": "opencode/2.0.15", "X-Opencode-Session": session})
        args = {"path": key + ".txt"}
        content = key + ":" + (LONG_RESULT if key == "claude-same-a" else "结果😀")
        first = {"model": key, "stream": False}
        answer = complete_body(protocol) | {"model": key, "id": "reply-" + key}
        text, thought = "answer:" + key, "reasoning:" + key
        if protocol == "messages":
            call = {"type": "tool_use", "id": CALL_ID, "name": "Read", "input": args}
            first |= {"max_tokens": 100, "system": "You are Claude Code.",
                      "tools": [{"name": "Read", "input_schema": {"type": "object"}}],
                      "messages": [{"role": "user", "content": "question:" + key}]}
            answer |= {"content": [{"type": "thinking", "thinking": thought, "signature": "signature:" + key},
                {"type": "redacted_thinking", "data": "opaque:" + key},
                {"type": "text", "text": text}, call], "stop_reason": "tool_use"}
            follow = first | {"messages": [*first["messages"], {"role": "assistant", "content": answer["content"]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": CALL_ID, "content": content}]}]}
            visible = {"plain": thought}
            hidden = {"redacted"}
        elif protocol == "chat":
            call = {"id": CALL_ID, "type": "function", "function": {"name": "Read", "arguments": json.dumps(args)}}
            first["messages"] = [{"role": "user", "content": "question:" + key}]
            message = {"role": "assistant", "content": text, "reasoning": thought, "tool_calls": [call]}
            # The registered Ollama response fingerprint selects the reasoning
            # dialect on loopback; no real provider hostname or request is used.
            answer |= {"system_fingerprint": "fp_ollama", "choices": [
                {"index": 0, "finish_reason": "tool_calls", "message": message}]}
            follow = first | {"messages": [*first["messages"], message,
                {"role": "tool", "tool_call_id": CALL_ID, "content": content}]}
            visible, hidden = {"plain": thought}, set()
        else:
            call = {"type": "function_call", "id": "item-" + key, "call_id": CALL_ID,
                    "name": "Read", "arguments": json.dumps(args), "status": "completed"}
            first["input"] = [{"role": "user", "content": "question:" + key}]
            answer["output"] = [{"type": "reasoning", "id": "reason-" + key,
                "summary": [{"type": "summary_text", "text": thought}], "encrypted_content": "opaque:" + key},
                {"type": "message", "id": "text-" + key, "role": "assistant", "status": "completed",
                 "content": [{"type": "output_text", "text": text}]}, call]
            follow = first | {"input": [*first["input"], *answer["output"],
                {"type": "function_call_output", "call_id": CALL_ID, "output": content}]}
            visible, hidden = {"summary": thought}, {"encrypted"}
        follow_answer = complete_body(protocol) | {"model": key, "id": "finished-" + key}
        if protocol == "chat":
            follow_answer["system_fingerprint"] = "fp_ollama"
        result.append({"key": key, "client": "claude_code" if client == "claude" else client,
            "session": session, "protocol": protocol,
            "headers": headers, "request": first, "answer": answer, "follow": follow,
            "follow_answer": follow_answer,
            "args": args, "result": content, "visible": visible, "hidden": hidden})
    return result
