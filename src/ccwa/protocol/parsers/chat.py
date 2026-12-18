# feature_ids: PRO-01, PRO-02, PRO-03, PRO-04
"""Chat choices and tool indexes stay independent across interleaved chunks."""
from dataclasses import replace

from ccwa.protocol.blocks import contents, call, block, reasoning_fields
from ccwa.protocol.origin import pointer
from ccwa.protocol.types import Termination


class ChatParser:
    def __init__(self, builder):
        self.b = builder
        self.tools = {}
        self.tool_ids = {}
        self.terminal = False

    def full(self, doc):
        self._envelope(doc, streaming=False)

    def feed(self, doc, name=None):
        self._envelope(doc, streaming=True)

    def _envelope(self, doc, streaming):
        b, value = self.b, doc.value
        b.inspect(doc, value, "", "chat_response", full_chat=not streaming)
        if value.get("error") is not None:
            b.error(doc, value["error"])
        if isinstance(value.get("id"), str) and value["id"] not in b.response_ids:
            b.response_ids.append(value["id"])
        b.usage(doc, value.get("usage"), "/usage")
        choices = value.get("choices", [])
        if not isinstance(choices, list):
            b.unknown_value(doc, "/choices", choices, reason="choices_not_array")
            return
        for position, choice in enumerate(choices):
            path = pointer("/choices", position)
            if not isinstance(choice, dict) or type(choice.get("index")) is not int or choice["index"] < 0:
                b.unknown_value(doc, path, choice, reason="missing_choice_index")
                continue
            b.inspect(doc, choice, path, "choice", full_chat=not streaming)
            index = choice["index"]
            stable = f"/choices/{index}/message"
            source_name = "delta" if streaming else "message"
            message = choice.get(source_name, {})
            if not isinstance(message, dict):
                b.unknown_value(doc, pointer(path, source_name), message, reason="invalid_message")
                continue
            mp = pointer(path, source_name)
            cid = b.container("response", stable, message.get("role", "assistant"), "message", candidate=index)
            b.inspect(doc, message, mp, "message")
            b.usage(doc, choice.get("usage"), pointer(path, "usage"))
            if streaming:
                self._delta(doc, message, mp, stable, cid, index)
            else:
                contents(b, doc, message.get("content"), pointer(mp, "content"), cid, stable=stable + "/content")
                reasoning_fields(b, doc, message, mp, cid, stable)
                calls = message.get("tool_calls", [])
                if isinstance(calls, list):
                    for j, tool in enumerate(calls):
                        if isinstance(tool, dict):
                            call(b, doc, tool, pointer(pointer(mp, "tool_calls"), j), cid,
                                 stable=stable + f"/tool_calls/{j}")
                        else:
                            b.unknown_value(doc, pointer(pointer(mp, "tool_calls"), j), tool, reason="invalid_tool_call")
                if isinstance(message.get("function_call"), dict):
                    call(b, doc, message["function_call"], pointer(mp, "function_call"), cid, stable=stable + "/function_call")
                for field in ("refusal", "audio"):
                    if message.get(field) is not None:
                        block(b, doc, {"type": field, field: message[field]}, pointer(mp, field), cid, stable=stable + "/" + field)
            reason = choice.get("finish_reason")
            if isinstance(reason, str):
                b.terminate(reason, doc.ref(pointer(path, "finish_reason")), candidate=index, terminal=not streaming)
                if not streaming:
                    self.terminal = True
                for (candidate, _), state in self.tools.items():
                    if candidate == index:
                        state.payload["complete"] = True
                        state.refs.append(doc.ref(pointer(path, "finish_reason"), "finalize"))

    def _delta(self, doc, message, path, stable, cid, choice):
        b = self.b
        for name in ("content", *b.profile.reasoning_fields):
            if name not in message or message[name] is None:
                continue
            value = message[name]
            fp = pointer(path, name)
            if name == "reasoning_details":
                reasoning_fields(b, doc, {name: value}, path, cid, stable)
                continue
            if not isinstance(value, str):
                b.unknown_value(doc, fp, value, reason="invalid_delta")
                continue
            if name == "content" and b.profile.text_mode == "unverified":
                b.unknown_value(doc, fp, value, reason="unverified_delta_mode")
                continue
            kind = "text" if name == "content" else "reasoning"
            state = b.part(cid, stable + "/" + name, kind, doc.ref(fp, "append"))
            if kind == "reasoning":
                state.payload["visibility"] = "plain"
            operation = "replace" if b.profile.text_mode == "replace" else "append"
            b.field(state, "content", value, doc.ref(fp, operation), operation)
        calls = message.get("tool_calls", [])
        if not isinstance(calls, list):
            b.unknown_value(doc, pointer(path, "tool_calls"), calls, reason="invalid_tool_calls")
            return
        for position, tool in enumerate(calls):
            tp = pointer(pointer(path, "tool_calls"), position)
            if not isinstance(tool, dict):
                b.unknown_value(doc, tp, tool, reason="invalid_tool_call")
                continue
            b.inspect(doc, tool, tp, "call")
            raw_index, call_id = tool.get("index"), tool.get("id")
            if not isinstance(call_id, str) or not call_id:
                call_id = None
            if type(raw_index) is int and raw_index >= 0:
                key = (choice, raw_index)
            elif call_id:
                matches = [key for key, ids in self.tool_ids.items() if key[0] == choice and call_id in ids]
                if len(matches) > 1:
                    b.unknown_value(doc, tp, tool, reason="ambiguous_tool_id")
                    continue
                key = matches[0] if matches else (choice, "id:" + call_id)
            else:
                b.unknown_value(doc, tp, tool, reason="orphan_tool_delta")
                continue
            previous = self.tool_ids.get(key, set())
            if call_id and previous and call_id not in previous:
                b.unknown_value(doc, tp, tool, reason="conflicting_tool_id")
                continue
            if call_id:
                self.tool_ids.setdefault(key, set()).add(call_id)
            fp = pointer(tp, "function") if "function" in tool else pointer(tp, "custom") if "custom" in tool else tp
            function = tool.get("function", tool.get("custom", tool))
            if not isinstance(function, dict):
                b.unknown_value(doc, fp, function, reason="invalid_tool_delta")
                continue
            b.inspect(doc, function, fp, "function")
            if key not in self.tools:
                state = b.part(cid, stable + f"/tool_calls/{key[1]}", "tool_call", doc.ref(tp, "append"))
                state.payload.update(call_id=call_id, name=None, namespace=None, execution="client", complete=False)
                state.text["arguments"] = []
                self.tools[key] = state
            state = self.tools[key]
            if call_id:
                state.payload["call_id"] = call_id
            for name in ("name", "namespace"):
                if isinstance(function.get(name), str) and function[name]:
                    state.payload[name] = function[name]
                    state.refs.append(doc.ref(pointer(fp, name), "replace"))
            name = "arguments" if "arguments" in function else "input" if "input" in function else None
            if name is not None:
                op = b.profile.arguments_mode
                b.field(state, "arguments", function[name], doc.ref(pointer(fp, name), op), op)
        if "function_call" in message:
            legacy = message["function_call"]
            if isinstance(legacy, dict):
                self._delta(doc, {"tool_calls": [{"index": 0, "function": legacy}]}, path, stable + "/legacy", cid, choice)

    def done(self, ref):
        self.terminal = True
        for index, term in self.b.terminations.items():
            self.b.terminations[index] = replace(term, terminal_event_seen=True)
        self.b.termination = replace(self.b.termination, terminal_event_seen=True, event_ref=ref)

    def finish(self):
        terms = list(self.b.terminations.values())
        reasons = {term.reason for term in terms}
        if len(reasons) == 1 and not self.b.errors:
            self.b.termination = replace(terms[0], terminal_event_seen=self.terminal)
        elif self.terminal:
            self.b.termination = replace(self.b.termination, terminal_event_seen=True)
