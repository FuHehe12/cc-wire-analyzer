# feature_ids: PRO-01, PRO-02, PRO-03, PRO-04
"""Shared structural normalization of complete/history content blocks."""
from ccwa.protocol.known import (TEXT_TYPES, MEDIA_TYPES, CALL_TYPES, RESULT_TYPES, RECOGNIZED_OTHER)
from ccwa.protocol.origin import pointer


def block(builder, doc, value, path, cid, *, stable=None, complete=True, operation="finalize"):
    stable = path if stable is None else stable
    if isinstance(value, str):
        if btag := builder.profile.think_tag:
            if "<" + btag + ">" in value:
                from ccwa.protocol.tags import tagged_text
                return tagged_text(builder, doc, value, path, cid, stable)
        state = builder.part(cid, stable, "text", doc.ref(path, operation))
        builder.field(state, "content", value, doc.ref(path, operation))
        return state
    if not isinstance(value, dict):
        return other(builder, doc, value, path, cid, stable, "invalid_block")
    raw_type = value.get("type", "text" if "text" in value else "unknown")
    if not isinstance(raw_type, str):
        return other(builder, doc, value, path, cid, stable, "invalid_block_type")
    context = "block" if raw_type in {"thinking", "redacted_thinking", "tool_use", "server_tool_use", "tool_result"} else "item" if raw_type in CALL_TYPES | RESULT_TYPES else "part"
    builder.inspect(doc, value, path, context)
    if raw_type in TEXT_TYPES:
        state = builder.part(cid, stable, "text", doc.ref(path, operation))
        builder.field(state, "content", value.get("text", ""), doc.ref(pointer(path, "text"), operation))
    elif raw_type == "thinking":
        state = builder.part(cid, stable, "reasoning", doc.ref(path, operation))
        text = value.get("thinking", "")
        state.payload["visibility"] = "plain" if text else "signature" if value.get("signature") else "plain"
        if "thinking" in value:
            builder.field(state, "content", text, doc.ref(pointer(path, "thinking"), operation))
        if "signature" in value:
            builder.field(state, "signature_ref", value["signature"], doc.ref(pointer(path, "signature"), operation))
    elif raw_type == "redacted_thinking":
        state = builder.part(cid, stable, "reasoning", doc.ref(path, operation))
        state.payload["visibility"] = "redacted"
        builder.field(state, "content", value.get("data", ""), doc.ref(pointer(path, "data"), operation))
    elif raw_type in CALL_TYPES:
        state = call(builder, doc, value, path, cid, stable=stable, complete=complete,
                     operation=operation, inspected=True)
    elif raw_type in RESULT_TYPES:
        state = result(builder, doc, value, path, cid, stable=stable, operation=operation)
    elif raw_type in MEDIA_TYPES:
        state = builder.part(cid, stable, "media", doc.ref(path, operation))
        source = value.get("source", {})
        if isinstance(source, dict):
            builder.inspect(doc, source, pointer(path, "source"), "source")
        state.payload.update(media_type=raw_type, declared_mime=value.get("mime_type", source.get("media_type") if isinstance(source, dict) else None),
                             declared_size=value.get("size"))
        builder.field(state, "location", value, doc.ref(path, operation))
    else:
        state = other(builder, doc, value, path, cid, stable, "unrendered_type" if raw_type in RECOGNIZED_OTHER else "unknown_type",
                      recognized=raw_type in RECOGNIZED_OTHER)
    return state


def other(b, doc, value, path, cid, stable, reason, recognized=False):
    state = b.part(cid, stable, "other", doc.ref(path))
    state.payload.update(raw_type=value.get("type", "unknown") if isinstance(value, dict) else type(value).__name__, reason=reason)
    b.field(state, "content", value, doc.ref(path))
    unknown = b.unknown_value(doc, path, value, reason=reason, kind="content", recognized=recognized)
    state.unknowns.append(unknown)
    return state


def call(b, doc, value, path, cid, *, stable=None, complete=True, operation="finalize", inspected=False):
    stable = path if stable is None else stable
    state = b.part(cid, stable, "tool_call", doc.ref(path, operation))
    raw_type = value.get("type", "function")
    if not isinstance(raw_type, str):
        raw_type = "unknown"
    function = value.get("function", value.get("custom", value))
    if not isinstance(function, dict):
        b.unknown_value(doc, path, value, reason="invalid_tool_call")
        function = {}
    fp = pointer(path, "function") if "function" in value else pointer(path, "custom") if "custom" in value else path
    # Messages blocks and Responses items already checked the outer fields in their own context.
    if not inspected:
        b.inspect(doc, value, path, "call" if "function" in value else "item")
    if fp != path:
        b.inspect(doc, function, fp, "function")
    execution = "server" if raw_type in {"server_tool_use", "mcp_call", "web_search_call", "file_search_call", "code_interpreter_call"} else "client"
    state.payload.update(call_id=value.get("call_id", value.get("id")), name=function.get("name", raw_type),
                         namespace=function.get("namespace", value.get("server_label")), execution=execution, complete=complete)
    key = "arguments" if "arguments" in function else "input" if "input" in function else "action" if "action" in function else None
    if raw_type == "custom_tool_call" and key == "input":
        state.payload["argument_format"] = "text"
    if key is not None:
        b.field(state, "arguments", function[key], doc.ref(pointer(fp, key), operation))
    elif "arguments" not in state.text:
        b.field(state, "arguments", "", doc.ref(path, operation))
    return state


def result(b, doc, value, path, cid, *, stable=None, operation="finalize"):
    state = b.part(cid, path if stable is None else stable, "tool_result", doc.ref(path, operation))
    raw_type = value.get("type", "tool_result")
    if not isinstance(raw_type, str):
        raw_type = "unknown"
    error = "reported_error" if value.get("is_error") is True or value.get("error") is not None else "no_error_flag" if value.get("is_error") is False else "unknown"
    state.payload.update(call_id=value.get("tool_use_id", value.get("call_id", value.get("tool_call_id"))),
                         error_marker=error, execution="client" if raw_type in {"tool_result", "function_call_output", "custom_tool_call_output"} else "server")
    key = "content" if "content" in value else "output"
    content = value.get(key)
    b.field(state, "content", content, doc.ref(pointer(path, key), operation))
    if isinstance(content, list):
        sub = b.container(doc.direction, (stable or path) + "/result", raw_type=raw_type, parent=cid,
                          candidate=b.containers[cid]["candidate"])
        contents(b, doc, content, pointer(path, key), sub)
    return state


def contents(b, doc, value, path, cid, *, stable=None, operation="finalize"):
    if isinstance(value, list):
        return [block(b, doc, v, pointer(path, i), cid,
                      stable=pointer(stable or path, i), operation=operation) for i, v in enumerate(value)]
    if value is not None:
        return [block(b, doc, value, path, cid, stable=stable, operation=operation)]
    return []


def reasoning_fields(b, doc, message, path, cid, stable):
    for name in b.profile.reasoning_fields:
        if name not in message or message[name] is None:
            continue
        value, source = message[name], pointer(path, name)
        if name == "reasoning_details" and isinstance(value, list):
            for i, detail in enumerate(value):
                dp = pointer(source, i)
                if not isinstance(detail, dict):
                    other(b, doc, detail, dp, cid, pointer(stable, i), "invalid_reasoning_detail")
                    continue
                b.inspect(doc, detail, dp, "reasoning_detail")
                state = b.part(cid, pointer(stable + "/" + name, i), "reasoning", doc.ref(dp))
                kind = detail.get("type")
                state.payload["visibility"] = "encrypted" if kind == "reasoning.encrypted" else "summary" if kind == "reasoning.summary" else "plain"
                for field in ("text", "summary", "data"):
                    if field in detail:
                        b.field(state, "content", detail[field], doc.ref(pointer(dp, field)))
                if "signature" in detail:
                    b.field(state, "signature_ref", detail["signature"], doc.ref(pointer(dp, "signature")))
        elif isinstance(value, str):
            state = b.part(cid, stable + "/" + name, "reasoning", doc.ref(source))
            state.payload["visibility"] = "plain"
            b.field(state, "content", value, doc.ref(source))
        else:
            other(b, doc, value, source, cid, stable + "/" + name, "invalid_reasoning_field")
