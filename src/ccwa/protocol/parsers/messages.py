# feature_ids: PRO-01, PRO-02, PRO-04
"""Messages blocks are keyed by (message_index, content_block_index)."""
from dataclasses import replace

from ccwa.protocol.blocks import block
from ccwa.protocol.detect import is_message_count
from ccwa.protocol.known import MESSAGES_EVENTS
from ccwa.protocol.origin import pointer


class MessagesParser:
    def __init__(self, builder):
        self.b = builder
        self.blocks = {}
        self.current = 0
        self.closed = set()
        self.terminal = False

    def full(self, doc):
        b, value = self.b, doc.value
        if (is_message_count(b.exchange.path) and 200 <= (b.exchange.status_code or 0) < 300
                and "error" not in value):
            b.inspect(doc, value, "", "message_count")
            count = value.get("input_tokens")
            if type(count) is int and count >= 0:
                b.usage(doc, {"input_tokens": count}, "/input_tokens", mode="estimate")
            elif "input_tokens" in value:
                b.unknown_value(doc, "/input_tokens", count, reason="invalid_token_count")
            else:
                b.unknown_value(doc, "", value, reason="invalid_token_count")
            return
        b.inspect(doc, value, "", "messages_response")
        if "error" in value:
            b.error(doc, value["error"])
        cid = b.container("response", "/message/0", value.get("role", "assistant"), "message")
        for i, item in enumerate(value.get("content", []) if isinstance(value.get("content"), list) else []):
            block(b, doc, item, pointer("/content", i), cid, stable=f"/message/0/content/{i}")
        b.usage(doc, value.get("usage"), "/usage")
        if isinstance(value.get("id"), str):
            b.response_ids.append(value["id"])
        raw = value.get("stop_reason")
        if isinstance(raw, str):
            b.terminate(raw, doc.ref("/stop_reason"), terminal=True)
            self.terminal = True

    def feed(self, doc, name=None):
        b, event = self.b, doc.value
        kind = event.get("type", name)
        b.inspect(doc, event, "", "message_event")
        if not isinstance(kind, str) or kind not in MESSAGES_EVENTS:
            b.unknown_value(doc, "", event, kind="event", event_type=kind, reason="unknown_event")
            return
        if name and kind and name != kind:
            b.unknown_value(doc, "/type", kind, reason="event_name_type_conflict")
        message_index = event.get("message_index", self.current)
        if type(message_index) is not int or message_index < 0:
            b.unknown_value(doc, "/message_index", message_index, reason="invalid_index")
            return
        self.current = message_index
        cid = b.container("response", f"/message/{message_index}", "assistant", "message")
        if kind == "message_start":
            msg = event.get("message")
            if not isinstance(msg, dict):
                b.unknown_value(doc, "/message", msg, reason="invalid_message_start")
                return
            b.inspect(doc, msg, "/message", "messages_response")
            b.usage(doc, msg.get("usage"), "/message/usage")
            if isinstance(msg.get("id"), str) and msg["id"] not in b.response_ids:
                b.response_ids.append(msg["id"])
            if isinstance(msg.get("content"), list):
                for i, value in enumerate(msg["content"]):
                    state = block(b, doc, value, f"/message/content/{i}", cid,
                                  stable=f"/message/{message_index}/content/{i}", complete=False)
                    self.blocks[(message_index, i)] = (value.get("type") if isinstance(value, dict) else None, state)
        elif kind.startswith("content_block_"):
            index = event.get("index")
            if type(index) is not int or index < 0:
                b.unknown_value(doc, "", event, reason="missing_block_index")
                return
            key, stable = (message_index, index), f"/message/{message_index}/content/{index}"
            if kind == "content_block_start":
                value = event.get("content_block")
                if not isinstance(value, dict) or key in self.blocks:
                    b.unknown_value(doc, "", event, reason="conflicting_block_start")
                    return
                state = block(b, doc, value, "/content_block", cid, stable=stable, complete=False)
                self.blocks[key] = (value.get("type"), state)
            elif key not in self.blocks or key in self.closed:
                b.unknown_value(doc, "", event, reason="orphan_delta", kind="event")
            elif kind == "content_block_stop":
                self.closed.add(key)
                state = self.blocks[key][1]
                if state and state.kind == "tool_call":
                    state.payload["complete"] = True
                if state:
                    state.refs.append(doc.ref("", "finalize"))
            else:
                raw_type, state = self.blocks[key]
                delta = event.get("delta")
                if not isinstance(delta, dict):
                    b.unknown_value(doc, "/delta", delta, reason="invalid_delta")
                    return
                b.inspect(doc, delta, "/delta", "message_delta")
                dtype = delta.get("type")
                rules = {"text_delta": ({"text"}, "text", "content"),
                         "thinking_delta": ({"thinking"}, "thinking", "content"),
                         "signature_delta": ({"thinking"}, "signature", "signature_ref"),
                         "input_json_delta": ({"tool_use", "server_tool_use"}, "partial_json", "arguments")}
                rule = rules.get(dtype) if isinstance(dtype, str) else None
                if rule is None or raw_type not in rule[0] or not isinstance(delta.get(rule[1]), str):
                    b.unknown_value(doc, "/delta", delta, reason="conflicting_delta_type")
                    return
                name, target = rule[1:]
                # Initial tool input {} is a placeholder when JSON deltas arrive.
                if dtype == "input_json_delta" and "streamed_arguments" not in state.payload:
                    state.text["arguments"] = []
                    state.payload["streamed_arguments"] = True
                b.field(state, target, delta[name], doc.ref("/delta/" + name, "append"), "append")
                if dtype == "thinking_delta" and delta[name]:
                    state.payload["visibility"] = "plain"
                elif dtype == "signature_delta" and not any(state.text.get("content", [])):
                    state.payload["visibility"] = "signature"
        elif kind == "message_delta":
            delta = event.get("delta", {})
            if isinstance(delta, dict):
                b.inspect(doc, delta, "/delta", "message_delta")
                raw = delta.get("stop_reason")
                if isinstance(raw, str):
                    b.terminate(raw, doc.ref("/delta/stop_reason"))
            b.usage(doc, event.get("usage"), "/usage")
        elif kind == "message_stop":
            self.terminal = True
            b.termination = replace(b.termination, terminal_event_seen=True, event_ref=doc.ref(""))
        elif kind == "error":
            b.error(doc, event.get("error", event), "/error" if "error" in event else "")

    def finish(self):
        if self.blocks.keys() - self.closed:
            self.b.reasons.append("unclosed_content_blocks")
