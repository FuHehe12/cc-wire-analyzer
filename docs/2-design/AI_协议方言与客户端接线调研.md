---
tags: [通信分析, 协议解析, 研究验证]
date: 2026-09-26
source: 厂商官方文档、dsh 与 opencode 本机安装包源码、各开源项目源码
---

# 协议方言与客户端接线调研

本文是 0.5.x [架构总览](架构总览.md)里「协议解析」和「客户端接入」两层的依据。它回答三个问题：三种 LLM 协议在各家厂商那里有哪些不一样的写法，dsh 和 opencode 实际发什么、认什么，一键启动怎么只接管一个进程。

证据分三类：官方文档（查于 2026-09-26）、本机安装包源码（dsh 0.1.5-rc.1，opencode v2.0.15），以及开源项目源码（vLLM、SGLang、Ollama、openai-python）。**全部是静态核对，没有启动客户端、没有请求真实模型。** 标「未证实」的只有社区资料或推断，标「未查到」的是文档没写。进入实现前，每条都要用真实录制的样本再确认一遍。

## 一、结论

- **按协议分解析器，不按客户端分。** dsh 一个客户端就用到了全部三种协议：默认路由走 Chat Completions，另一套路由按厂商走三种中的任意一种，联网搜索还单独走一条非流式的 Anthropic Messages。opencode 也一样，同一家厂商可以有三条路。
- **Chat Completions 的方言最多，但大部分是换个字段名。** 查一张对照表就能解决的占多数。真正要改解析逻辑的有五处，见第三节。
- **Anthropic Messages 的方言很少。** 第三方兼容接口只是字段多几个少几个、某些块不支持，事件结构一致。唯一要改逻辑的是 AWS Bedrock 旧接口的二进制分帧，本期不做。
- **请求侧也要解析。** 历史消息里回传的思考内容，各家写法不同，有的缺了直接返回 400。「这一轮有没有把思考回传」本身就是排查线索。
- **改代理地址会让客户端发的请求变样。** dsh 和 opencode 都靠上游地址里的域名判断厂商，再决定请求里写哪些字段。一键启动必须保住原来的厂商识别，否则录到的不是平时真实发出的请求。

## 二、Chat Completions 方言对照

### 思考内容

| 厂商 | 响应里放在哪 | 多轮要不要回传 | 开关参数 |
|---|---|---|---|
| OpenAI | 不给思考内容，只在用量里给思考 token 数 | 不适用 | `reasoning_effort` |
| DeepSeek | `reasoning_content` | 带工具时必须回传之前所有轮，缺了返回 400 | `thinking.type`、`reasoning_effort` |
| 通义（百炼） | `reasoning_content`，首块是空串 | 默认不需要，开 `preserve_thinking` 才读 | `enable_thinking`、`thinking_budget` 等 |
| 智谱 | `reasoning_content` | 保留思考模式下必须原样回传 | `thinking.type`、`clear_thinking` |
| Kimi | `reasoning_content`，一定先于正文 | 新模型必须回传 | `thinking{type,keep}` 或 `reasoning_effort` |
| MiniMax | 默认写在正文的 `<think>` 标签里；设 `reasoning_split` 后改放 `reasoning_content` 和 `reasoning_details` | 必须回传完整消息 | `thinking.type` |
| OpenRouter | `reasoning`（字符串）加 `reasoning_details`（数组，含加密块和签名） | 原样回传 `reasoning_details`，不能改顺序 | `reasoning{effort,...}` |
| Gemini 兼容接口 | 官方没写；社区资料说在正文的 `<thought>` 标签里（未证实） | 工具调用要回传 `thought_signature`，缺了返回 400（未证实） | `reasoning_effort` |
| vLLM | `reasoning`（由 `reasoning_content` 改名而来） | 接受历史里的思考 | 启动参数 `--reasoning-parser` |
| SGLang | `reasoning_content` | 两种字段名都接受 | `separate_reasoning` |
| Ollama | `reasoning` | 历史里的会转回思考 | `reasoning_effort` |

vLLM、SGLang 没配思考解析参数时，思考也会以标签形式留在正文里。

### 工具调用与用量

| 厂商 | 流式工具调用怎么分块 | 缓存用量字段 | 流式时用量在哪 |
|---|---|---|---|
| OpenAI | 按 `index` 拼，id 和 name 可能为空，参数分段 | `prompt_tokens_details.cached_tokens`、`cache_write_tokens` | 要开 `include_usage`，最后单独一块，choices 为空 |
| DeepSeek | 首块带 id 和 name，后续只有参数 | `prompt_cache_hit_tokens`，也给 `cached_tokens` | 不管开没开，都在带结束原因的最后一块 |
| 通义 | name 只在首块；数组或对象参数默认一次给全，开 `tool_stream` 才分段；后续块的 id 可能是空串或重复 | `cached_tokens`，显式缓存另有写入字段 | 单独一块，choices 为空 |
| 智谱 | 要开 `tool_stream` 才分段 | `cached_tokens`；opencode 源码显示还有顶层的 `cached_tokens` | 未查到 |
| Kimi | 文档的结构定义里没有 `index` | 顶层和明细里各有一份 | 文档三处说法矛盾；opencode 源码按 `choices[0].usage` 处理 |
| OpenRouter | 未查到 | `cached_tokens`、`cache_write_tokens`，另给费用 | 总会给；最后一块会再重复一次结束原因 |
| Ollama | 每块都给完整参数，不分段 | `cached_tokens` | 结束之后单独一块 |
| vLLM、SGLang | 由服务端从正文里解析；缺 id 时服务端补 | `cached_tokens` | 最后一块；另有「每块都带」的选项 |

**输入 token 数里包不包含缓存命中，各家不同。** OpenAI 系的输入数包含命中量；Anthropic 系（包括 Kimi、百炼的 Anthropic 兼容接口）不包含；通义的文本 token 里还包含思考 token。统计费用和缓存命中率时必须按方言换算，不能直接相加。

### 结束与出错

| 厂商 | 结束原因的扩展值 | 流的结束与出错 |
|---|---|---|
| OpenAI | 标准集合：`stop`、`length`、`tool_calls`、`content_filter`，外加已废弃的 `function_call` | 有 `[DONE]`；出错时 data 里是 `{"error":...}` |
| DeepSeek | `insufficient_system_resource`、`aborted` | 有 `[DONE]` |
| 智谱 | `sensitive`、`network_error`、`model_context_window_exceeded` | 有 `[DONE]` |
| OpenRouter | 统一成标准值，原始值放 `native_finish_reason`；另有 `error` | 中间插注释行；出错时 HTTP 仍是 200，顶层出现 `error` |
| MiniMax | 流式只列了 `stop`、`length` | 有没有 `[DONE]` 未查到；另有 `base_resp` 和敏感内容标记 |
| vLLM | 指定具体工具时返回 `stop` 而不是 `tool_calls` | 出错时先发错误再发 `[DONE]` |
| Ollama、SGLang | 有工具调用时把 `stop` 改成 `tool_calls` | 有 `[DONE]` |

## 三、对解析层的要求

### 查表就能解决的

1. 思考字段名：`reasoning_content`、`reasoning`、`reasoning_text`、`reasoning_details` 统一映射成「思考」。加密内容和签名原样保存，不展示正文。dsh 和 opencode 的实际取法都是按这个顺序取第一个非空的。
2. 缓存用量：字段名按方言映射，同时按方言写明「输入数包不包含缓存命中」。
3. 结束原因：统一成标准集合，原始值另存。扩展值归到「异常中断」「安全拦截」「超出长度」几类。
4. 其他非标准字段：搜索结果、敏感内容标记、费用、引用等，原样放进「附加信息」，并交给盲区雷达统计。

### 要改解析逻辑的

1. **正文里的思考标签**：MiniMax 默认如此，vLLM、SGLang 没配解析参数时也如此。需要一个流式切分器，能处理标签被切断在两个块之间的情况。标签写法（`<think>`、`<thought>` 等）做成方言配置。dsh 和 opencode 的代码里都没有处理这件事，它们是靠请求参数让厂商把思考分开放的。
2. **工具调用拼接**：主键用 `index`，没有 `index` 时退到 id，再退到出现顺序。不能「看到 id 就新开一个调用」，因为有的厂商每块都重复 id。有的厂商每块给完整参数，要能识别是覆盖还是追加。
3. **用量的位置**：可能在空 choices 块、最后一个内容块、`choices[].usage`、或者每一块。规则：以整条流里最后一个非空用量为准，顶层和 choice 内部都要看。重复出现的结束原因不能当成第二次结束。
4. **增量还是累计**：MiniMax 疑似每块发的是累计文本（未证实）。方言里留一个开关，拿真实录制确认后再定。
5. **流的结束和出错**：不能依赖 `[DONE]`，连接正常关闭就当结束；但要记下「有没有收到协议层的结束信号」，缺了标成不完整。出错有三种样子要都认：data 里的 `{"error":...}`、OpenRouter 的 `error` 加结束原因 `error`、Anthropic 的 `event: error`。SSE 注释行要跳过，但转发时必须原样立即转出，dsh 靠它给 300 秒空闲超时计时。

### 请求侧

请求里要解析的不只是新的用户输入：历史消息里回传的思考（`reasoning_content`、`reasoning_details`、Anthropic 的 thinking 块、Gemini 的 `thought_signature`）、工具结果、图片和文件引用（DeepSeek 专有的 `{type:"file",file_id}` 块和 `/files` 上传）。展示时标出「这一轮没有回传思考」，对排查 400 错误和模型前后不连贯很有用。

### 怎么判断是哪家方言

先看上游域名，再看特征字段（例如 `system_fingerprint` 是 `fp_ollama`，思考用的是 `reasoning` 还是 `reasoning_content`）。判不出来就按标准 OpenAI 解析，同时把不认识的字段交给盲区雷达，不能因为判不出方言就丢内容。

## 四、Anthropic Messages 与 Responses 的方言

**Anthropic Messages**：官方 SSE 带事件名，有 ping，出错发 `event: error`，没有 `[DONE]`；用量出现在 `message_start` 和 `message_delta`，后者是累计值。官方要求客户端容忍未知事件类型。

- 第三方兼容接口（DeepSeek、Kimi、智谱、MiniMax、百炼）：忽略部分参数，不支持部分块类型；Kimi 多一个思考 token 明细、缓存写入分两档，401 的错误体是 OpenAI 格式。事件结构都和官方一致。
- AWS Bedrock 旧接口用二进制事件流分帧，模型名写在 URL 里，版本号写在请求体里；新接口和官方一致。Google Vertex 模型名写在 URL 里。这两家本期不做一键接入，也就不做专门解析。

**OpenAI Responses**：第三方实现（DeepSeek、OpenRouter、vLLM、Ollama）大多无状态，思考给明文，不给加密内容，流以 `response.completed` 等事件结束，没有 `[DONE]`。OpenAI 官方和百炼支持 `previous_response_id` 引用服务端历史，这种情况下本工具看不到完整上下文，要明确标出「引用了未录到的历史」。opencode 还有一种上下文压缩请求。

## 五、dsh（本机 0.1.5-rc.1）

**路由与协议**：两个模型适配器可以同时用。默认的 `deepseek-official` 路由不用 SDK，直接发 Chat Completions 到 `{baseURL}/chat/completions`，上传图片时还调 `{baseURL}/files`。`llm-pi-ai` 路由用和 pi 共用的 pi-ai 库，按厂商走三种协议之一。联网搜索工具不经这两个适配器，直接以非流式 Anthropic Messages 发到 DeepSeek 的 Anthropic 兼容接口，带服务端搜索工具。

**请求里的非标准字段**：默认路由固定带 `stream_options.include_usage`，思考用 `thinking` 加 `reasoning_effort`，历史里回传 `reasoning_content`；另有两个模型用不到的顶层字段 `dsh_plugin_packages`、`dsh_session_log`。pi-ai 路由的思考开关按厂商有十一种写法。

**客户端自报信号**：user-agent 是 `deepseek-harness/<版本>`；默认路由另带 `x-deepseek-harness-user-id`、`x-deepseek-harness-session-id`（子代理的值和主线不同）、`x-deepseek-harness-compact: 1`（只在压缩上下文的请求上出现）。没有父会话 id。pi-ai 路由上会话信号很弱。

**一键启动**：

- 默认路由：设环境变量 `DEEPSEEK_BASE_URL`，地址不带 `/v1`。前提是 `settings.yaml` 里没写 `baseURL`，写了就以文件为准，环境变量失效。启动前要检查这一条。
- 联网搜索：设 `DEEPSEEK_SEARCH_BASE_URL`。
- pi-ai 路由：没有环境变量，用 `dsh --patch overlay.yml` 叠加一份配置（依据 README 推断，未实测）。
- dsh 对回环地址不走系统代理，本机开着 Clash 不影响。

## 六、opencode v2（本机 v2.0.15）

**路由与协议**：v2 不再用 Vercel AI SDK，改用自己的协议库。配置里写的 `@ai-sdk/openai-compatible` 走 Chat Completions，`@ai-sdk/openai` 走 Responses，`@ai-sdk/anthropic` 走 Messages。本机当前模型是智谱，走 Chat Completions。

**请求里的非标准字段**：固定带 `stream_options.include_usage`；按厂商加 `store:false`、`max_completion_tokens` 或 `max_tokens`、`tool_stream`、各种思考开关。配置里的 `body` 会深度合并进请求体，所以请求里可能出现任意字段。

**客户端自报信号**：每个请求带 `x-opencode-session`、`x-opencode-project`、`x-opencode-client`，user-agent 是 `opencode/<渠道>/<版本>/<名称>`。**子会话额外带 `x-parent-session-id`**，是三家里唯一能凭报文把子代理挂到父级的信号。`prompt_cache_key` 取的是父会话 id，子代理和主线共用，不能拿它分会话。

**一键启动**：

- 用环境变量 `OPENCODE_CONFIG_CONTENT` 传一段 JSON 配置，优先级最高，不用碰被 cc-switch 管理的全局配置。
- **必须加 `--standalone`**。本机平时用共用的后台服务：服务已经在跑时，前台进程的环境变量对它不起作用；服务没在跑时，前台会用自己的环境变量拉起一个常驻服务，代理地址被永久带进去，影响之后所有会话。`--standalone` 起一个私有服务，随客户端退出而结束。私有服务和平时共用同一个会话数据库（推断）。
- OpenAI 和 xAI 的 Responses 默认走 WebSocket，HTTP 代理录不到。接线时要在配置里写 `transport: "http"`。

## 七、改代理地址的副作用

dsh 的 pi-ai 路由和 opencode 都靠上游地址里的子串（如 `deepseek.com`、`api.z.ai`）判断厂商，再决定请求里写哪些字段。地址改成 `http://127.0.0.1:端口` 后会被当成标准 OpenAI，多发 `store:false`、`max_completion_tokens` 这类字段，有的厂商会因此报错，录到的也不是平时真实的请求。

可行的解法是**把原上游的域名写进代理地址的路径里**，例如 `http://127.0.0.1:端口/api.deepseek.com/...`。客户端的子串判断照样命中，代理也能从路径里直接读出该转发给谁，一个端口就能同时接多个客户端、多个上游。这个做法还没实测，是架构里「客户端接入」一层的首选方案。opencode 改现有 provider 的地址但不改它的 id，也能保住按 id 识别的那部分。

## 来源

- dsh：本机 `%APPDATA%\npm\node_modules\@deepseek-ai\dsh\node_modules` 下的 `dsh-llm-deepseek`、`dsh-llm-pi-ai`、`dsh-web-search-deepseek`、`dsh-base`，以及 `@earendil-works/pi-ai` 0.85.1 的 `dist/api`。
- opencode：本机 `%APPDATA%\npm\node_modules\@opencode\cli\bin\opencode.exe` 的内嵌代码；源码 [anomalyco/opencode v2.0.15](https://github.com/anomalyco/opencode/tree/v2.0.15/packages)，重点在 `ai/src/protocols/openai-chat.ts`、`core/src/aisdk-native.ts`、`core/src/session/model-request.ts`、`cli/src/services/standalone.ts`。
- OpenAI：[openai-python](https://github.com/openai/openai-python) v3.19.2 的类型定义与流式解析。
- DeepSeek：[思考模式](https://api-docs.deepseek.com/guides/thinking_mode)、[Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion)、[上下文缓存](https://api-docs.deepseek.com/guides/kv_cache)、[Anthropic 兼容](https://api-docs.deepseek.com/guides/anthropic_api)、[Responses 兼容](https://api-docs.deepseek.com/guides/responses_api/)。
- 通义百炼：[OpenAI 兼容](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions)、[深度思考](https://help.aliyun.com/zh/model-studio/deep-thinking)、[上下文缓存](https://help.aliyun.com/zh/model-studio/context-cache)、[工具调用](https://help.aliyun.com/zh/model-studio/qwen-function-calling)。
- 智谱：[对话补全](https://docs.bigmodel.cn/api-reference/模型-api/对话补全)、[思考模式](https://docs.z.ai/guides/capabilities/thinking-mode)、[工具流式输出](https://docs.z.ai/guides/tools/stream-tool)、[Z.ai 对话补全](https://docs.z.ai/api-reference/llm/chat-completion)。
- Kimi：[Chat](https://platform.kimi.com/docs/api/chat)、[思考模型](https://platform.kimi.com/docs/guide/use-kimi-k2-thinking-model)、[Messages](https://platform.kimi.ai/docs/api/messages)。
- MiniMax：[OpenAI 兼容](https://platform.minimax.cn/docs/api-reference/text-openai-api)、[文本对话](https://platform.minimax.io/docs/api-reference/text-chat)、[Anthropic 兼容](https://platform.minimax.io/docs/api-reference/text-anthropic-api)。
- OpenRouter：[思考 token](https://openrouter.ai/docs/use-cases/reasoning-tokens)、[流式](https://openrouter.ai/docs/api-reference/streaming)、[接口总览](https://openrouter.ai/docs/api-reference/overview)。
- Gemini：[OpenAI 兼容](https://ai.google.dev/gemini-api/docs/openai)（2026-09-02 更新）；思考标签与签名的说法来自社区资料，未证实。
- vLLM：[思考输出](https://docs.vllm.ai/en/latest/features/reasoning_outputs.html)、[工具调用](https://docs.vllm.ai/en/latest/features/tool_calling.html)，源码 v0.30.0。SGLang：[思考分离](https://docs.sglang.io/advanced_features/separate_reasoning.html)，源码 v0.5.20。Ollama：[OpenAI 兼容](https://docs.ollama.com/api/openai-compatibility)，源码 v0.34.4。
- Anthropic：[流式消息](https://platform.claude.com/docs/en/build-with-claude/streaming)、[Vertex](https://platform.claude.com/docs/en/build-with-claude/claude-on-vertex-ai)、[Bedrock](https://platform.claude.com/docs/en/build-with-claude/claude-in-amazon-bedrock)；AWS [InvokeModelWithResponseStream](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_InvokeModelWithResponseStream.html)。
