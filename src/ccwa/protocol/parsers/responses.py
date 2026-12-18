# feature_ids: PRO-01, PRO-02, PRO-04
"""Responses items, parts and done snapshots; zero is always a valid index."""
from ccwa.protocol.blocks import block, contents, call, other
from ccwa.protocol.known import CALL_TYPES, RESULT_TYPES, RESPONSES_EVENTS
from ccwa.protocol.origin import pointer


def response_item(b, doc, value, path, stable, *, operation="finalize", complete=True):
    if not isinstance(value, dict):
        b.unknown_value(doc, path, value, reason="invalid_output_item")
        return None
    raw_type = value.get("type", "message" if "role" in value else "unknown")
    if not isinstance(raw_type, str):
        b.unknown_value(doc, path, value, reason="invalid_item_type")
        return None
    b.inspect(doc, value, path, "item")
    cid = b.container(doc.direction, stable, value.get("role"), raw_type)
    if raw_type == "message":
        contents(b, doc, value.get("content"), pointer(path, "content"), cid,
                 stable=stable + "/content", operation=operation)
    elif raw_type == "reasoning":
        for field, visibility in (("summary", "summary"), ("content", "plain")):
            values = value.get(field, [])
            if isinstance(values, list):
                for i, part in enumerate(values):
                    pp = pointer(pointer(path, field), i)
                    if not isinstance(part, dict):
                        other(b, doc, part, pp, cid, stable + f"/{field}/{i}", "invalid_reasoning_part")
                        continue
                    b.inspect(doc, part, pp, "part")
                    state = b.part(cid, stable + f"/{field}/{i}", "reasoning", doc.ref(pp, operation))
                    state.payload["visibility"] = visibility
                    b.field(state, "content", part.get("text", ""), doc.ref(pointer(pp, "text"), operation))
        if value.get("encrypted_content") is not None:
            state = b.part(cid, stable + "/encrypted_content", "reasoning", doc.ref(pointer(path, "encrypted_content"), operation))
            state.payload["visibility"] = "encrypted"
            b.field(state, "content", value["encrypted_content"], doc.ref(pointer(path, "encrypted_content"), operation))
    elif raw_type in CALL_TYPES:
        call(b, doc, value, path, cid, stable=stable + "/call", complete=complete,
             operation=operation, inspected=True)
    else:
        block(b, doc, value, path, cid, stable=stable + "/value", complete=complete, operation=operation)
    return cid


class ResponsesParser:
    def __init__(self, builder):
        self.b = builder
        self.items, self.ids, self.parts = {}, {}, set()
        self.terminal = False

    def full(self, doc, value=None, path="", terminal=True):
        b = self.b
        value = doc.value if value is None else value
        b.inspect(doc, value, path, "responses_response")
        if isinstance(value.get("id"), str) and value["id"] not in b.response_ids:
            b.response_ids.append(value["id"])
        b.usage(doc, value.get("usage"), pointer(path, "usage"))
        if value.get("error") is not None:
            b.error(doc, value["error"], pointer(path, "error"))
        output = value.get("output", [])
        if isinstance(output, list):
            for i, item in enumerate(output):
                self._item(doc, item, pointer(pointer(path, "output"), i), i, "finalize")
        else:
            b.unknown_value(doc, pointer(path, "output"), output, reason="output_not_array")
        status = value.get("status")
        details = value.get("incomplete_details")
        raw = details.get("reason", status) if isinstance(details, dict) else status
        if isinstance(raw, str) and raw not in {"in_progress", "queued"}:
            term = b.terminate(raw, doc.ref(pointer(path, "incomplete_details") if details else pointer(path, "status")), terminal=terminal)
            if term.reason == "normal" and any(p.kind == "tool_call" and p.payload.get("execution") == "client" for p in b.parts.values() if b.containers[p.container_id]["direction"] == "response"):
                from dataclasses import replace
                b.termination = replace(term, reason="tool_call")
            self.terminal = terminal

    def _item(self, doc, value, path, index, operation):
        if not isinstance(value, dict):
            self.b.unknown_value(doc, path, value, reason="invalid_output_item")
            return
        old = self.items.get(index)
        raw_type = value.get("type", "unknown")
        if not isinstance(raw_type, str):
            self.b.unknown_value(doc, path, value, reason="invalid_item_type")
            return
        if old and old != raw_type:
            self.b.unknown_value(doc, path, value, reason="conflicting_item_type")
            return
        self.items[index] = raw_type
        identifier = value.get("id")
        if isinstance(identifier, str):
            if identifier in self.ids and self.ids[identifier] != index:
                self.b.unknown_value(doc, path, value, reason="conflicting_item_id")
                return
            self.ids[identifier] = index
        response_item(self.b, doc, value, path, f"/output/{index}", operation=operation,
                      complete=operation != "append")
        if isinstance(value.get("content"), list):
            for j in range(len(value["content"])):
                self.parts.add((index, "content", j))
        if isinstance(value.get("summary"), list):
            for j in range(len(value["summary"])):
                self.parts.add((index, "summary", j))

    def feed(self, doc, name=None):
        b, event = self.b, doc.value
        kind = event.get("type", name)
        b.inspect(doc, event, "", "response_event")
        if not isinstance(kind, str) or kind not in RESPONSES_EVENTS:
            b.unknown_value(doc, "", event, kind="event", event_type=kind, reason="unknown_event")
            return
        if name and kind and name != kind:
            b.unknown_value(doc, "/type", kind, reason="event_name_type_conflict")
        if kind == "error":
            b.error(doc, event.get("error", event), "/error" if "error" in event else "")
            return
        if isinstance(event.get("response"), dict):
            self.full(doc, event["response"], "/response", terminal=kind in {"response.completed", "response.failed", "response.incomplete"})
            return
        if kind == "response.metadata":
            # Response-wide metadata has no output item or content index.
            return
        index = event.get("output_index")
        identifier = event.get("item_id")
        if index is None and isinstance(identifier, str):
            index = self.ids.get(identifier)
        if type(index) is not int or index < 0:
            b.unknown_value(doc, "", event, reason="orphan_output_event", kind="event")
            return
        if isinstance(identifier, str) and identifier in self.ids and self.ids[identifier] != index:
            b.unknown_value(doc, "", event, reason="conflicting_output_index")
            return
        stable = f"/output/{index}"
        if kind in {"response.output_item.added", "response.output_item.done"}:
            self._item(doc, event.get("item"), "/item", index, "append" if kind.endswith("added") else "finalize")
            return
        if index not in self.items:
            b.unknown_value(doc, "", event, reason="orphan_delta", kind="event")
            return
        cid = b.container("response", stable, raw_type=self.items[index])
        is_summary = "reasoning_summary" in kind
        category = "summary" if is_summary else "content"
        part_index = event.get("summary_index") if is_summary else event.get("content_index")
        if kind in {"response.content_part.added", "response.content_part.done", "response.reasoning_summary_part.added", "response.reasoning_summary_part.done"}:
            if type(part_index) is not int or part_index < 0:
                b.unknown_value(doc, "", event, reason="missing_content_index")
                return
            pp = stable + f"/{category}/{part_index}"
            value = event.get("part")
            if is_summary and isinstance(value, dict):
                state = b.part(cid, pp, "reasoning", doc.ref("/part", "finalize"))
                state.payload["visibility"] = "summary"
                b.field(state, "content", value.get("text", ""), doc.ref("/part/text", "finalize"))
            else:
                block(b, doc, value, "/part", cid, stable=pp,
                      operation="append" if kind.endswith("added") else "finalize")
            self.parts.add((index, category, part_index))
            return
        tool = kind.startswith(("response.function_call_arguments.", "response.custom_tool_call_input.", "response.mcp_call.arguments."))
        if tool:
            pp, target, pkind = stable + "/call", "arguments", "tool_call"
        elif kind.startswith(("response.output_text.", "response.reasoning_text.", "response.reasoning_summary_text.")):
            if (index, category, part_index) not in self.parts:
                b.unknown_value(doc, "", event, reason="orphan_content_delta")
                return
            pp, target = stable + f"/{category}/{part_index}", "content"
            pkind = "reasoning" if "reasoning" in kind else "text"
        else:
            b.unknown_value(doc, "", event, kind="event", event_type=kind,
                            reason="recognized_event_not_rendered", recognized=True)
            return
        is_delta = kind.endswith(".delta")
        field = "delta" if is_delta else "arguments" if "arguments" in kind else "input" if tool else "text"
        value = event.get(field)
        if not isinstance(value, str):
            b.unknown_value(doc, pointer("", field), value, reason="invalid_delta_value")
            return
        operation = "append" if is_delta else "finalize"
        state = b.part(cid, pp, pkind, doc.ref(pointer("", field), operation))
        if state is None:
            return
        if pkind == "reasoning":
            state.payload["visibility"] = "summary" if is_summary else "plain"
        b.field(state, target, value, doc.ref(pointer("", field), operation), "append" if is_delta else "replace")
        if tool and not is_delta:
            state.payload["complete"] = True

    def finish(self):
        pass
