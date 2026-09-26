---
tags: [通信分析, 协议解析, LLM接口]
date: 2026-09-26
source: Anthropic 与 OpenAI 官方接口参考（2026-09-26 抓取核对）
---

# 三种 LLM 协议对比：Chat Completions、Responses、Messages

本文是 0.5.x 协议层的基础材料，回答三种协议在请求、响应、流式三个环节上各长什么样、差在哪。各家厂商在同一协议上的变体见[协议方言与客户端接线调研](AI_协议方言与客户端接线调研.md)，本文只讲官方写法。字段取值按 2026-09-26 的官方接口参考逐条核对过，没核对到的会注明。

## 一、官方手册

OpenAI 的手册页面在网址末尾加 `.md` 能拿到纯文本版，适合给 AI 读。旧域名 `platform.openai.com/docs/api-reference/...` 会拒绝访问，要用下面的新网址。

| 协议 | 读什么 | 网址 |
|---|---|---|
| OpenAI Chat Completions | 接口参考（请求和响应字段） | https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create |
| | 流式分块格式 | https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events |
| OpenAI Responses | 接口参考 | https://developers.openai.com/api/reference/resources/responses/methods/create |
| | 流式事件（全部事件类型） | https://developers.openai.com/api/reference/resources/responses/streaming-events |
| | 从 Chat Completions 迁移（两者差异讲得最清楚的一篇） | https://developers.openai.com/api/docs/guides/migrate-to-responses |
| | 对话状态（服务端存历史） | https://developers.openai.com/api/docs/guides/conversation-state |
| OpenAI 两者共用 | 工具调用指南 | https://developers.openai.com/api/docs/guides/function-calling |
| | 推理（思考）指南 | https://developers.openai.com/api/docs/guides/reasoning |
| | 流式指南 | https://developers.openai.com/api/docs/guides/streaming-responses |
| Anthropic Messages | 接口参考 | https://platform.claude.com/docs/en/api/messages |
| | 流式事件 | https://platform.claude.com/docs/en/build-with-claude/streaming |
| | 工具调用 | https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview |
| | 思考 | https://platform.claude.com/docs/en/build-with-claude/extended-thinking |
| | 提示词缓存 | https://platform.claude.com/docs/en/build-with-claude/prompt-caching |
| | 错误 | https://platform.claude.com/docs/en/api/errors |
| | 版本头 | https://platform.claude.com/docs/en/api/versioning |

建议阅读顺序：先读 OpenAI 的迁移指南，它把 Chat Completions 和 Responses 的差异讲得最清楚；再读 Anthropic 的流式事件页，它把 Messages 的事件顺序和每种增量都举了例子。

## 二、三句话说清区别

- **Chat Completions**：一串消息进，一条消息出。工具调用塞在助手消息的一个字段里，工具结果是一条单独的 `tool` 角色消息。最老、最简单，也是各家兼容得最多、方言最多的一种。OpenAI 已经不再往它上面加新能力。
- **Messages**：一串消息进，一条消息出，但每条消息由若干「内容块」组成。思考、正文、工具调用、工具结果都是块，按顺序排在一起。流式时按块开始、块增量、块结束来发。
- **Responses**：一串「条目」进，一串条目出，输入和输出用的是同一套条目类型。消息、思考、工具调用、工具结果、内置工具的执行记录都是平级的条目。还能让服务端保存历史，下次只发一个上次响应的编号。

打个比方：Chat Completions 像对讲机，一人一句；Messages 像一页页带小标题的记录单，每页分段；Responses 像操作日志，每一行是一个独立事件，谁都能往里加。

## 三、请求

| 项目 | Chat Completions | Responses | Messages |
|---|---|---|---|
| 地址 | `POST /v1/chat/completions` | `POST /v1/responses` | `POST /v1/messages` |
| 认证头 | `Authorization: Bearer` | `Authorization: Bearer` | `x-api-key`，另有必填的 `anthropic-version` 和可选的 `anthropic-beta` |
| 系统提示词 | 作为消息放进列表，角色是 `system` 或 `developer` | 顶层 `instructions`，也可以放 `system`、`developer` 角色的消息条目 | 顶层 `system`，字符串或文本块数组 |
| 对话历史 | `messages` 数组 | `input`：字符串或条目数组 | `messages` 数组 |
| 角色 | `developer`、`system`、`user`、`assistant`、`tool`，以及已废弃的 `function` | 消息条目的角色有 `user`、`assistant`、`system`、`developer`；工具调用和结果是独立条目，不是角色 | 只有 `user` 和 `assistant` |
| 消息内容 | 字符串，或内容片段数组（文本、图片、音频、文件） | 条目的内容片段（`input_text`、`input_image`、`input_file` 等） | 字符串，或内容块数组（文本、图片、文档、工具结果、思考等） |
| 工具定义 | `{type:"function", function:{name, description, parameters, strict}}`，定义套在 `function` 里；另有 `custom` 类型 | `{type:"function", name, description, parameters, strict}`，拍平了；另有大量内置工具（联网搜索、文件搜索、MCP、shell、打补丁、代码解释器等） | `{name, description, input_schema}`；服务端工具另有类型（联网搜索、网页抓取、代码执行等） |
| 严格模式默认 | 默认不严格 | 省略时先尝试严格模式，不兼容就退回并报 `strict:false` | 另有写法，不在此比较 |
| 历史里的工具调用 | 助手消息的 `tool_calls[]`：`{id, type:"function", function:{name, arguments}}`，参数是 JSON 字符串 | `function_call` 条目：`{call_id, name, arguments}`，参数是 JSON 字符串 | 助手消息里的 `tool_use` 块：`{id, name, input}`，参数是 JSON 对象 |
| 历史里的工具结果 | 单独一条 `role:"tool"` 消息，`tool_call_id` 指回调用 | `function_call_output` 条目，`call_id` 指回调用 | 用户消息里的 `tool_result` 块，`tool_use_id` 指回调用，可带 `is_error` |
| 历史里的思考 | 官方不支持；第三方加 `reasoning_content` 等字段 | `reasoning` 条目，带摘要和加密内容，不存服务端时要原样回传 | `thinking` 块（带 `signature`）和 `redacted_thinking` 块，工具调用循环中必须原样回传 |
| 输出上限 | `max_completion_tokens`（`max_tokens` 已废弃） | `max_output_tokens` | `max_tokens`，必填 |
| 思考开关 | `reasoning_effort` | `reasoning:{effort, summary}` | `thinking:{type:"enabled"/"adaptive"/"disabled", budget_tokens}`，另有 `output_config.effort` |
| 服务端状态 | 没有，每次发完整历史 | 可选：`store` 加 `previous_response_id`，或 `conversation` | 没有，每次发完整历史 |
| 缓存 | 自动；可选 `prompt_cache_key` | 自动；可选 `prompt_cache_key` | 在块上打 `cache_control` 标记，或顶层自动缓存 |

**同一件事的三种写法**：模型调了一次 `read_file`，客户端执行后把结果发回去。下面是第二次请求里这段历史的样子（省略了其他字段）。

Chat Completions：

```json
{"messages": [
  {"role": "user", "content": "看看 a.txt"},
  {"role": "assistant", "content": null,
   "tool_calls": [{"id": "call_1", "type": "function",
                   "function": {"name": "read_file", "arguments": "{\"path\":\"a.txt\"}"}}]},
  {"role": "tool", "tool_call_id": "call_1", "content": "文件内容……"}
]}
```

Responses：

```json
{"input": [
  {"role": "user", "content": "看看 a.txt"},
  {"type": "function_call", "call_id": "call_1", "name": "read_file", "arguments": "{\"path\":\"a.txt\"}"},
  {"type": "function_call_output", "call_id": "call_1", "output": "文件内容……"}
]}
```

Messages：

```json
{"messages": [
  {"role": "user", "content": "看看 a.txt"},
  {"role": "assistant", "content": [
    {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "a.txt"}}]},
  {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "toolu_1", "content": "文件内容……"}]}
]}
```

注意三处不同：工具结果在 Chat Completions 里是单独一种角色，在 Responses 里是单独一种条目，在 Messages 里藏在用户消息里；参数在 OpenAI 两种里是字符串，在 Messages 里是对象；配对用的字段名三家都不一样。

## 四、非流式响应

| 项目 | Chat Completions | Responses | Messages |
|---|---|---|---|
| 顶层 | `{id, object:"chat.completion", model, choices[], usage}` | `{id, object:"response", status, output[], usage, incomplete_details, error}` | `{id, type:"message", role:"assistant", model, content[], stop_reason, stop_sequence, usage}` |
| 输出放在哪 | `choices[i].message`，里面有 `content`、`refusal`、`tool_calls`、`annotations` | `output[]` 条目列表：`message`、`reasoning`、`function_call`、`mcp_call`、`web_search_call` 等近三十种 | `content[]` 块列表：`text`、`thinking`、`redacted_thinking`、`tool_use`、`server_tool_use`、各种服务端工具结果块 |
| 多个候选 | 支持，`n` 个 `choices` | 不支持 | 不支持 |
| 为什么停 | `choices[i].finish_reason`：`stop`、`length`、`tool_calls`、`content_filter`，已废弃的 `function_call` | 顶层 `status`：`completed`、`incomplete`、`failed`、`cancelled`、`in_progress`、`queued`；未完成时 `incomplete_details.reason`：`max_output_tokens`、`max_messages`、`content_filter`、`steered`。要调工具不是一种停止原因，看 `output` 里有没有 `function_call` 条目 | `stop_reason`：`end_turn`、`tool_use`、`max_tokens`、`stop_sequence`、`pause_turn`、`refusal`、`model_context_window_exceeded` |
| 用量 | `prompt_tokens`、`completion_tokens`、`total_tokens`；明细 `prompt_tokens_details.cached_tokens`、`cache_write_tokens`，`completion_tokens_details.reasoning_tokens` | `input_tokens`、`output_tokens`、`total_tokens`；明细 `input_tokens_details.cached_tokens`、`cache_write_tokens`，`output_tokens_details.reasoning_tokens` | `input_tokens`、`output_tokens`、`cache_creation_input_tokens`、`cache_read_input_tokens`；缓存写入另按 5 分钟和 1 小时两档细分 |
| 输入数含不含缓存 | 含：缓存命中是 `prompt_tokens` 的一部分 | 含：缓存命中是 `input_tokens` 的一部分 | 不含：总输入要把三项相加 |

用量这一行最容易出错。同样叫「输入 token」，OpenAI 两种是总数，Anthropic 是没命中缓存的那部分。直接拿来比或相加，缓存命中率和费用都会算错。

## 五、流式

| 项目 | Chat Completions | Responses | Messages |
|---|---|---|---|
| 分帧 | SSE，只有 `data:` 行，没有事件名 | SSE，每个事件带类型名和递增的 `sequence_number` | SSE，每个事件有 `event:` 行，数据里也带同样的 `type` |
| 每块是什么 | 一个 `chat.completion.chunk`，里面是 `choices[i].delta`：`role`、`content`、`refusal`、`tool_calls` 的增量 | 带类型的事件，比如 `response.output_text.delta`、`response.function_call_arguments.delta` | `message_start` → 每个块的 `content_block_start`、若干 `content_block_delta`、`content_block_stop` → `message_delta` → `message_stop` |
| 结构层次 | 平的，只有「第几个选项的第几个工具调用」 | 三层：响应 → 输出条目（`output_item.added`/`done`）→ 内容片段（`content_part.added`/`done`） | 两层：消息 → 内容块 |
| 正文增量 | `delta.content` | `response.output_text.delta` | `text_delta` |
| 思考增量 | 官方没有；第三方用 `delta.reasoning_content` 等 | `response.reasoning_summary_text.delta`、`response.reasoning_text.delta` | `thinking_delta`，结束前再来一个 `signature_delta` |
| 工具参数增量 | `delta.tool_calls[]`，按 `index` 拼，`id` 和名字只在第一块 | `response.function_call_arguments.delta`，结束时 `.done` 给完整参数 | `input_json_delta` 的 `partial_json`，块结束后拼起来才是完整 JSON |
| 用量在哪 | 默认不给；开 `stream_options.include_usage` 后在最后一块，那一块的 `choices` 为空 | 在结束事件携带的完整响应里 | `message_start` 给输入用量，`message_delta` 给累计的输出用量 |
| 结束信号 | `data: [DONE]` | `response.completed`、`response.incomplete`、`response.failed` 三选一，没有 `[DONE]` | `message_stop`，没有 `[DONE]` |
| 保活 | 没有规定 | 没有规定 | `ping` 事件 |
| 流中出错 | `data:` 里出现 `{"error":…}` | `error` 事件 | `event: error`，如 `overloaded_error`；HTTP 状态可能仍是 200 |
| 其他 | 默认带 `obfuscation` 填充字段，让每块长度相近，防侧信道 | 事件种类多（文本、思考、各种内置工具进度、音频、图片生成、上下文压缩等近六十种）；还有 WebSocket 通道 | 官方要求客户端容忍没见过的事件类型 |

## 六、对解析器的意义

三种协议解析到[架构总览](架构总览.md)里的统一结构时，各字段从哪来：

| 统一结构 | Chat Completions | Responses | Messages |
|---|---|---|---|
| 系统提示词 | `system`/`developer` 角色的消息 | `instructions` 加 `system`/`developer` 消息条目 | 顶层 `system` |
| 用户输入 | `user` 消息 | `user` 消息条目 | `user` 消息里的文本、图片、文档块 |
| 正文 | `message.content` / `delta.content` | `message` 条目的 `output_text` | `text` 块 |
| 思考 | 官方无；按方言取 `reasoning_content` 等 | `reasoning` 条目（摘要、明文、加密内容） | `thinking` 和 `redacted_thinking` 块 |
| 工具调用 | `tool_calls[]` | `function_call`、`custom_tool_call`、`mcp_call` 等条目 | `tool_use`、`server_tool_use` 块 |
| 工具结果 | `tool` 角色消息 | `function_call_output` 等条目 | `tool_result` 块和各种服务端工具结果块 |
| 调用与结果的配对键 | `tool_calls[].id` ↔ `tool_call_id` | `call_id` ↔ `call_id` | `tool_use.id` ↔ `tool_use_id` |
| 结束原因 | `finish_reason` | `status` 加 `incomplete_details.reason`，再看有无工具调用条目 | `stop_reason` |
| 用量 | 输入数含缓存，要减去命中量才是未命中部分 | 同左 | 输入数不含缓存，三项分别给 |
| 服务端历史 | 无 | `previous_response_id` 或 `conversation` 引用了没发过来的历史，要标「看不到完整上下文」 | 无 |

几点对 0.5.x 设计有直接影响的：

- **Responses 最接近统一结构的形状。** 它本来就把消息、思考、工具调用、工具结果都当平级条目，统一结构可以借它的思路：一次交换就是输入条目列表加输出条目列表。
- **Messages 的工具结果藏在用户消息里。** 不能见到 user 就当新一轮。其他两种虽然把工具结果独立编码，也可能有附件、客户端注入、重试与摘要形成的 user 内容；三者都缺少通用的“人刚发送/Agent 正等待”信号，轮界限需显式依据或标为推断。
- **Responses 可以不发完整历史。** 用了 `previous_response_id` 的请求，本工具只看得到新增的部分。对话前缀比对、差分存储找参照都要考虑这种情况。
- **流式层次不同，解析器的状态机也不同。** Chat Completions 只要按选项和工具序号累加；Messages 要按块序号维护每个块；Responses 要按条目和片段两层维护，还要处理近六十种事件里本工具不关心的那些（原样保留，不能报错）。
- **三种协议都有「HTTP 200 但流里出错」的情况。** 不能只看 HTTP 状态判断成功与否。
