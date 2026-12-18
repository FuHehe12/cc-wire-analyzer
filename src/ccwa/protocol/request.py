# feature_ids: PRO-01, PRO-02, PRO-03, PRO-04
"""Request/history normalization. System messages are legal at any position."""
from ccwa.protocol.blocks import contents, call, result, reasoning_fields, block
from ccwa.protocol.known import request_fields, BUILTIN_TOOLS
from ccwa.protocol.origin import pointer
from ccwa.protocol.types import ParsedRequest, Parameter, ToolDefinition, freeze


def _parse_tools(b, doc, values, path_root, tools, detail, *, responses=False, namespace=None):
    if not isinstance(values, list):
        b.unknown_value(doc, path_root, values, reason="tools_not_array")
        return
    for i, tool in enumerate(values):
        path = pointer(path_root, i)
        if not isinstance(tool, dict):
            b.unknown_value(doc, path, tool, reason="invalid_tool_definition")
            continue
        b.inspect(doc, tool, path, "tool")
        if responses and tool.get("type") == "namespace":
            name = tool.get("name")
            if namespace is not None or not isinstance(name, str) or not name:
                b.unknown_value(doc, path, tool, reason="invalid_tool_definition")
                continue
            children = tool.get("tools")
            if isinstance(children, list):
                detail(path, "tool_definition", tool, name=name, namespace_size=len(children))
            if "description" in tool:
                detail(pointer(path, "description"), "tool_definition", tool["description"],
                       name=name, namespace_description=True)
            _parse_tools(b, doc, children, pointer(path, "tools"), tools, detail,
                         responses=True, namespace=name)
            continue
        detail(path, "tool_definition", tool, definition_index=len(tools))
        nested = "function" if isinstance(tool.get("function"), dict) else "custom" if isinstance(tool.get("custom"), dict) else None
        definition = tool[nested] if nested else tool
        base = pointer(path, nested) if nested else path
        if nested:
            b.inspect(doc, definition, base, "tool")
        tk = b.identity("request", path, "tool")
        name = definition.get("name")
        schema_key = "input_schema" if "input_schema" in definition else "parameters" if "parameters" in definition else None
        if responses and schema_key is None and tool.get("type") == "custom" and "format" in definition:
            schema_key = "format"
        tools.append(ToolDefinition(tk, name if isinstance(name, str) else None, namespace or definition.get("namespace"),
                                    b.content(tk, "description", definition["description"]) if "description" in definition else None,
                                    b.content(tk, "schema", definition[schema_key]) if schema_key else None, doc.ref(path)))
        # Only client-explicit CC tools are assessed; arbitrary function names aren't CC capabilities.
        headers = {k.lower(): v for k, v in b.exchange.request_headers}
        if "x-claude-code-session-id" in headers and isinstance(name, str) and not name.startswith("mcp__") and name not in BUILTIN_TOOLS:
            b.unknown_value(doc, pointer(base, "name"), name, kind="client_tool", reason="unknown_builtin_tool")


def parse_request(b, doc, protocol):
    value = doc.value
    if not isinstance(value, dict):
        b.unknown_value(doc, "", value, reason="request_not_object")
        return ParsedRequest()
    instructions, tools, parameters, histories = [], [], [], []
    metadata = b.container("request", "$metadata", raw_type="metadata")
    details = b.container("request", "$metadata/fields", raw_type="metadata_fields", parent=metadata)
    def detail(path, kind, item, **payload):
        state = b.part(details, path, kind, doc.ref(path))
        state.payload.update(payload)
        start, end = doc.spans[path]
        # The token spelling (quotes, escapes, null, numeric precision) survives.
        b.field(state, "content", doc.data[start:end].decode("utf-8"), doc.ref(path))
    fields = request_fields(protocol, b.profile)
    excluded = {"messages", "input", "system", "instructions", "tools", "functions"}
    for key, item in value.items():
        if key in excluded:
            continue
        path = pointer("", key)
        known = key in fields
        representation = item
        if isinstance(item, (dict, list)) or isinstance(item, str) and len(item) > 1024:
            ref = b.content(b.identity("request", path, "parameter"), "value", item)
            representation = freeze({"type": type(item).__name__, "content": ref})
        parameter = Parameter(path, representation, "parameter." + key if known else None, known, doc.ref(path))
        parameters.append(parameter)
        detail(path, "parameter", item, parameter_path=path, known=known, value_type=type(item).__name__)
        if key in {"previous_response_id", "conversation"}:
            histories.append(parameter)
        if not known:
            b.unknown_value(doc, path, item, kind="parameter")
    for name in ("system", "instructions"):
        if name in value:
            path = pointer("", name)
            cid = b.container("request", path, "system", name)
            contents(b, doc, value[name], path, cid)
            instructions.append(cid)
    tool_values = value.get("tools", value.get("functions", []))
    tool_path = "/tools" if "tools" in value else "/functions"
    _parse_tools(b, doc, tool_values, tool_path, tools, detail, responses=protocol == "responses")
    if protocol == "responses":
        from ccwa.protocol.parsers.responses import response_item
        items = value.get("input", [])
        if isinstance(items, str):
            cid = b.container("request", "/input", "user", "input")
            contents(b, doc, items, "/input", cid)
        elif isinstance(items, list):
            for i, item in enumerate(items):
                path = pointer("/input", i)
                if isinstance(item, dict) and item.get("type") == "additional_tools":
                    b.inspect(doc, item, path, "item")
                    _parse_tools(b, doc, item.get("tools"), pointer(path, "tools"), tools, detail, responses=True)
                    continue
                cid = response_item(b, doc, item, path, path)
                if cid and b.containers[cid]["role"] in {"system", "developer"}:
                    instructions.append(cid)
        else:
            b.unknown_value(doc, "/input", items, reason="invalid_input")
    else:
        messages = value.get("messages", [])
        if not isinstance(messages, list):
            b.unknown_value(doc, "/messages", messages, reason="messages_not_array")
            messages = []
        for i, message in enumerate(messages):
            path = pointer("/messages", i)
            if not isinstance(message, dict):
                b.unknown_value(doc, path, message, reason="invalid_message")
                continue
            b.inspect(doc, message, path, "message")
            role = message.get("role")
            cid = b.container("request", path, role, "message")
            if role in {"system", "developer"}:
                instructions.append(cid)
            if role in {"tool", "function"}:
                result(b, doc, message, path, cid)
            else:
                contents(b, doc, message.get("content"), pointer(path, "content"), cid)
            reasoning_fields(b, doc, message, path, cid, path)
            calls = message.get("tool_calls", [])
            if isinstance(calls, list):
                for j, tool in enumerate(calls):
                    if isinstance(tool, dict):
                        call(b, doc, tool, pointer(pointer(path, "tool_calls"), j), cid)
                    else:
                        b.unknown_value(doc, pointer(pointer(path, "tool_calls"), j), tool, reason="invalid_tool_call")
            if isinstance(message.get("function_call"), dict):
                call(b, doc, message["function_call"], pointer(path, "function_call"), cid)
            for field in ("refusal", "audio"):
                if message.get(field) is not None:
                    block(b, doc, {"type": field, field: message[field]}, pointer(path, field), cid)
    model = value.get("model")
    return ParsedRequest(model if isinstance(model, str) else None, tuple(instructions), tuple(tools),
                         b.containers_for("request"), tuple(parameters), tuple(histories))
