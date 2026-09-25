# 多 Agent CLI 接入可行性调研

| 项 | 内容 |
|---|---|
| 状态 | 保留多客户端静态调研，研究边界已收窄为协议中立的通信过程分析；未实现通用多协议能力 |
| 日期 | 2026-09-19（同日静态复核与研究边界修订） |
| 调研对象 | OpenAI Codex CLI、opencode v2、DeepSeek Harness（dsh）、pi |
| 调研方式 | 开源源码与官方文档的静态核对，辅以本机已安装版本的只读检查；未做实际抓包验证 |
| 当前问题 | 不依赖客户端内部行为知识，通信证据能支持哪些过程分析；当前程序又保留了多少这些证据 |
| 后续正文 | [通信过程分析边界与验证](AI_通信过程分析边界与验证.md)，集中维护 H1（hypothesis 1，第一号假设：不依赖客户端内部行为，仅凭协议与通信证据能否把通信过程分析清楚）的判据、隔离验证结果与未覆盖范围 |
| 决策记录 | 原调研 `issues/closed/260919_多Agent接入可行性调研.md`；原方案复核 `issues/closed/260919_多Agent接入方案复核.md`；本次边界与验证 `issues/open/260919_通信过程分析独立性验证.md` |

> **证据范围**：「逐工具调研结果」保留 2026-09-19 对开源源码、官方文档及本机配置的静态核对，不是实际兼容性证明。「现有架构回顾」「本地复核」是对本仓库代码的静态审计。另文的隔离合成实验与这里的真实客户端静态材料分开报告，不能互相代替。

## 摘要

- 接入单位应先是协议与传输。客户端是否提供 base URL 覆盖是接线条件；客户端怎样命名、压缩、派生子代理，是另一层知识，不应成为读取模型输入、输出、用量、错误和协议内工具交互的前置条件。
- 原调研选取的 Anthropic Messages、OpenAI Responses、OpenAI Chat Completions 是一个可限定的研究范围，不是全部 LLM 协议。四个对象也存在 Gemini、Bedrock、WebSocket、压缩请求等路径，当前没有真实流量覆盖率或兼容性证据。
- 当前程序具备可复用的 HTTP 转发与存储机制，但透明转发不等于原始报文保真。请求 JSON 解析失败时正文不保存，SSE 只保存 Anthropic 聚合结果，非 SSE 正文有截断；不能先丢弃未知报文，再指望盲区雷达或新解析器把它恢复出来。
- 当前索引、动作账本和轨迹仍含 Claude Code 与 Anthropic 结构假设。通用化首先要把通信事实与客户端推断拆开，而非为每个客户端复制一套行为分类器。客户端来源可以未知，协议内关系也应允许未知，不能用相似提示词或时间邻近冒充事实。
- Agent 层面的调整统一归独立项目 `ai-harness-observability-260612`；CCWA 0.5.x 按协议层定位分叉演进，不承担 Harness 或约束器的设计与集成。
- 本轮只修订研究文档并验证限定假设，不修改程序。H1 必须分开回答“通信证据是否足够”与“当前实现是否已保留并解析”，具体结果见[通信过程分析边界与验证](AI_通信过程分析边界与验证.md)。

## 背景与目的

- 原调研由“Claude Code 分析器能否接入其他 Agent CLI”出发，把协议接入和客户端行为识别绑在同一路径上，因此逐一检查四个客户端的协议、接线方式与 Harness 特征。这些静态材料仍有接线与样本选择价值。
- 随后的讨论明确了更小的产品边界：CCWA 专注协议层通信分析，Agent 行为研究归独立项目。理解协议不要求先理解每个客户端内部流程，两项目也不以相互集成为目标。
- 当前要验证的是：在没有客户端专属身份与行为签名时，能否说明请求中出现了什么、模型返回了什么、工具调用与结果如何在协议中对应、反馈是否被后续请求携带，以及哪里缺少证据。不能把“模型收到某个结果文本”提升为“现实动作已成功”。

## 调研范围与方法

- 调研对象是四个开源 agent CLI：OpenAI Codex CLI、opencode v2、DeepSeek Harness（启动命令 `dsh`）、pi。
- 结论来自三方证据的交叉核对：GitHub 源码、官方文档、本机已安装版本的只读检查（配置文件结构、命令行帮助）。
- 遵守只读纪律：没有启动任何 agent 会话，没有抓取真实流量，没有修改任何配置。
- 本节方法仅适用于下文逐客户端材料与代码复核；这些结论属于静态核对结果。另文的本地隔离实验不启动真实 Agent、不请求收费模型，不构成这里四个客户端的端到端兼容性验收。
- 版本与时效：核对发生在 2026-09-19；各对象版本见对应小节。这四个项目迭代都很快，字段名与协议细节可能随版本变化。

## 术语约定

- **harness**：指 agent CLI 中包裹模型的执行框架，负责拼装系统提示、执行工具、管理上下文。这是社区已建立的叫法。
- **wire 协议 / wire 格式**：指客户端与模型服务之间 HTTP 报文的具体格式。这也是社区已建立的叫法。
- **本地 API 代理**：客户端通过 base URL 显式把请求发送给本地服务，再由它转发到上游。本工具当前采用这种接线；这不等同于支持任意网络抓包或任意 TLS、WebSocket 流量。
- **SSE（Server-Sent Events）**：指 HTTP 长连接上服务器逐块推送事件的流式传输方式，模型流式响应的主流载体。
- **base URL 覆盖**：指通过配置把客户端请求的 API 根地址改指到别处（例如本地代理）。各家配置项的字面写法不同（`baseURL`、`base_url`），本文统一称为 base URL 覆盖。
- **OAuth 订阅模式**：指用 ChatGPT、Claude Pro 等订阅账号登录获得访问权的模式，与直接填 API key 的模式相对。

## 现有架构回顾

- 当前 `src/proxy.py` 同时负责 HTTP 转发、响应解压、Anthropic SSE 聚合与落盘组织，尚无独立的原始证据层。它转发请求 bytes 与响应 chunks，但请求保存的是 JSON 解析结果，响应保存的是解析产物或截断正文。
- `src/capture_store.py` 的存储容器可复用，但写入和重建索引直接调用 `classifier.index_record`。该函数混合了通用通信字段、Anthropic 参数及 Claude Code 身份与行为推断。
- 界面和分析接口也不是只换响应内容块就能通用：`src/actions.py` 与 `src/observe_trace.py` 直接读取 Anthropic 请求消息中的工具结果，轨迹还依赖现有分类器生成的泳道。下图展示当前实现，不是下一阶段的目标架构。

```mermaid
flowchart LR
    A["客户端 HTTP 请求"] --> P["proxy.py<br/>转发 + Anthropic 解析"]
    P --> U["上游模型服务"]
    P --> B["录制<br/>JSON 请求 + 响应解析产物"]
    B --> I["classifier.index_record<br/>通信索引 + CC 推断"]
    I --> V["列表、轨迹、分析接口"]
    B --> V
```

## 逐工具调研结果

### OpenAI Codex CLI

- 身份：OpenAI 官方开源的编码 agent，源码在 github.com/openai/codex，以 Rust 为主，Apache-2.0 协议。核对时本机版本为 0.149.0，npm 最新稳定版为 0.155.1。
- wire 协议：只使用 OpenAI Responses API 一种协议。配置 `wire_api = "chat"` 已于 2026 年 2 月移除，现在配置即报错。
- 请求形态：原静态调研记录了携带对话历史、设置 `store=false` 的请求路径。不能仅据此断言所有模式的每个请求均自包含；服务端引用、压缩后的历史与其他传输分支仍要按实际报文确认。
- 推理内容不可见：请求恒带 `include: reasoning.encrypted_content`，wire 上只有推理摘要（summary），推理原文以加密字段回传。
- 特殊分支：部分新模型走 responses lite 形态，把工具定义和系统提示收进 developer 角色消息，顶层 `instructions` 与 `tools` 为空。识别特征是请求头 `x-openai-internal-codex-responses-lite: true`。
- base URL 覆盖：`~/.codex/config.toml` 顶层的 `openai_base_url` 或 `[model_providers.<id>]` 段的 `base_url` 都可以改写上游地址。OAuth 订阅模式与 API key 模式都尊重这个覆盖。运行时用 `-c` 参数传入即可，不需要改文件。
- WebSocket 障碍：内置 provider 默认开启 `supports_websockets=true`，会先尝试 WebSocket 传输，失败后回落 SSE。纯 HTTP 代理会先见到一次失败的 WebSocket 升级请求。配置自定义 provider 时该开关默认关闭。
- 备用通道：`CODEX_CA_CERTIFICATE` 环境变量可以注入自定义 CA 证书，因此不改配置、走 TLS 中间人也是一种可行路径。
- harness 行为：
  - 标题生成存在，使用专用小模型与 JSON schema 结构化输出。
  - 上下文压缩有两种：本地摘要请求与远端服务端压缩，远端方式的摘要以加密内容回传。
  - 没有 count_tokens 类网络请求，token 用量取自响应事件，压缩触发靠本地估算。
  - 子代理请求带有 `x-openai-subagent` 请求头标签，标签值标明用途（review、compact、memory_consolidation 等），这对行为分类非常有利。
  - 系统提示分层注入：基础提示走顶层 `instructions` 参数或 developer 消息，AGENTS.md 以带包裹标记的 user 消息进入历史。
- 官方背书：仓库自带一个只转发 Responses 端点的录制代理（`codex-responses-api-proxy`），官方文档演示了把客户端指向它。「代理录制」这条路线本身被官方认可。
- **复核订正**：本调研原将 Responses 解析器列为「待建」，遗漏了工作区自身的归档成果：`archive/codex-wire-analyzer-260807/` 是从本仓库 v0.4.9 分叉出去的 codex 流量分析器，已有基于 86 请求真实样本的 Responses 解析实现与报文解读文档。详见「本地复核」第一条。

### opencode v2

- 身份：Anomaly 公司（原 sst 组织）的开源编码 agent，源码在 github.com/anomalyco/opencode，TypeScript 项目。核对时本机版本为 v2.0.8。
- wire 协议：按 provider 而定，同一工具下多种并存。模型目录里有 222 个 provider：大多数走 Chat Completions API（含智谱编码套餐、DeepSeek、OpenRouter 等），少数走 Responses API、Anthropic Messages API、Gemini 或 Bedrock Converse。
- 版本过渡期注意：v2 正在从 Vercel AI SDK 迁移到自研 LLM 层，新旧两套配置键在当前版本并存；旧写法在 v2.0.8 上仍正常工作，新写法的完整行为未逐项验证。
- base URL 覆盖：`opencode.json` 的 `provider.<id>.options.baseURL` 是官方一等能力，源码注释明确支持「经代理或网关路由」的场景。OAuth 模式只影响 token 获取，模型请求端点仍可被覆盖。
- **本机注意（260919 复核）**：本机的 `opencode.json` 由 cc-switch 管理，会被程序化改写、快照写回旧值。手工改的 baseURL 可能在下次切换时被吃掉，且失败时不报错。实测前要确认这一条，否则会误判成「覆盖不生效」。
- harness 行为：
  - 标题生成存在，且 wire 特征极易识别：system 为空、不带工具、首条消息是固定的「Generate a title for this conversation」句式。
  - 上下文压缩存在，使用固定的结构化模板（目标、细节、工作状态等小节），是主对话之外的独立请求。
  - 没有 count_tokens 类网络请求，上下文管理用本地估算。
  - 子代理通过 task 工具实现，每次调用创建独立会话；结果以带任务标记的文本回传主会话。
  - 系统提示按环境、AGENTS.md、MCP 说明、技能清单的顺序拼成数组随请求发送。
- 原静态调研还发现 GitLab Duo 等 provider 的 WebSocket 路径；本次没有全路径实测，不能据此断言只有这些例外。

### DeepSeek Harness（dsh）

- 身份：DeepSeek 官方开源的 agent CLI，启动命令 `dsh`，源码在 github.com/deepseek-ai/deepseek-harness，TypeScript 插件化架构，处于 developer preview 阶段（官方明确警告会有破坏性变更）。核对时本机版本为 0.1.5-rc.1。
- wire 协议：双适配器并存。自家 DeepSeek 路由直接使用 Chat Completions 兼容格式（含 `reasoning_content` 思考字段与 `[DONE]` 哨兵）；其余 provider 经 pi-ai 库路由，支持包括 Anthropic Messages、Chat Completions、Responses 在内的十种 api 类型。
- base URL 覆盖：`settings.yaml` 的 `providers.<route>.baseURL` 可以把任意路由指到本地代理。配置在每次请求前重读，改完下一条请求即生效，无需重启。DeepSeek 路由另认 `DEEPSEEK_BASE_URL` 环境变量。
- **本机路径出入（260919 复核）**：本机 `settings.yaml` 的实际键路径带插件命名空间前缀，是 `llm-pi-ai.providers.<route>`，不是顶层 `providers.<route>`。本机只配了经 pi-ai 的路由、没有顶层 `providers:` 段，因此不能断定上面那条写错（DeepSeek 原生路由与 pi-ai 路由可能是两套位置），但**实测时照抄会找不到键**。
- OAuth 路由的覆盖属于合理推断，未实测。
- harness 行为：
  - 标题生成存在，识别特征是紧随首条用户消息的极小请求（max tokens 约 64）。
  - 上下文压缩叫 condensation，同样是一次独立的摘要请求。
  - token 计数纯本地实现，基于会话日志重放估算，不发网络请求。
  - 子代理在进程内派生，与父请求共用同一路由；wire 上表现为同一凭据下并行的另一条独立消息流。
  - 系统提示有一种 DeepSeek 特有模式：系统提示变更时追加到消息历史尾部而不是重写头部的 system 消息，这是为配合 KV cache 的做法；监控端会看到 system 内容出现在消息尾部。
  - 图片链路（DeepSeek 路由）先经 Files API 上传拿文件引用，失败时整请求重建为 base64 内联。
- 注意：npm 上存在一个同名但无关的 `dsh` 包，检索时不要混淆。

### pi

- 身份：earendil-works 组织（负责人 Mario Zechner，libGDX 作者）的开源极简编码 agent，源码在 github.com/earendil-works/pi，TypeScript 项目。核对时本机版本为 0.84.1。
- wire 协议：经 pi-ai 统一抽象层支持十种 api 类型，覆盖 Anthropic Messages、Chat Completions、Responses、Gemini、Bedrock 等。
- base URL 覆盖：`~/.pi/agent/models.json` 的 `providers.<id>.baseUrl` 是官方一等能力，官方文档的示例场景就是「把现有 provider 经代理重定向」。OAuth 订阅模式同样走覆盖后的地址。
- 关键发现：pi 在使用 Claude 订阅 OAuth 鉴权时会在 wire 上伪装成 Claude Code：使用同一个 OAuth client id、同样的 `anthropic-beta` 请求头，并把工具名改写成 Claude Code 的大小写规范。这部分流量用现有的 Anthropic Messages 解析器很可能直接可解析。
- **来源边界（260919 修订）**：共享或仿照 Claude Code 的报文特征，会降低来源推断的可信度；静态材料不足以证明所有实例在 wire 上不可区分。若仍按 Claude Code 专属规则解释混合数据，存在误归因风险，但这不妨碍按实际报文协议分析通信；未知客户端来源应保留未知，见「本地复核」第五条。
- WebSocket 与压缩障碍：pi 在使用 Codex 订阅时默认先尝试 WebSocket，SSE 回退路径的请求体是 zstd 压缩。源码里有强制 SSE 的配置项，但未实测。
- OAuth 刷新流量钩不住：授权与刷新 token 的端点是源码常量，不受 base URL 覆盖影响；这只影响刷新请求的录制，不影响模型请求。
- harness 行为：
  - 没有标题生成，没有 count_tokens 请求，子代理不是内置能力（官方示例用扩展起独立进程实现）。
  - 上下文压缩存在，是一次独立的摘要请求，system 提示是固定的指纹句。
  - 工具默认并行执行，与 Codex CLI 新模型的强制串行形成对照。

## 横向对比

### wire 协议覆盖

```mermaid
flowchart LR
    CX["OpenAI Codex CLI"] --> R["Responses API"]
    OC["opencode v2"] --> C["Chat Completions API"]
    OC --> R
    OC --> M["Anthropic Messages API"]
    OC --> G["Gemini 等其他"]
    DS["dsh"] --> C
    DS --> M
    PI["pi"] --> C
    PI --> M
    PI --> R
    CC["Claude Code（已支持）"] --> M
    M --> PM["解析器：已有（焊在录制层内）"]
    C --> PC["解析器：待建（从零）"]
    R --> PR["解析器：归档有可移植实现"]
```

- 三种协议（Chat Completions、Responses、Anthropic Messages）是原调研集中检查的范围；未统计真实路由用量，不能把配置支持清单换算为流量覆盖率。
- Gemini、Bedrock 等路径不在这次解析范围内；是否纳入取决于实际需求，不能标为已经兼容。
- **共享实现线索（260919 复核）**：dsh 的部分路由与 pi 共用 `pi-ai`，可减少重复阅读同一库的工作；dsh 原生 DeepSeek 路由与 opencode 迁移期分支仍有差别，不能把四个对象简单折算成已覆盖的固定几套栈。
- **实现参考与覆盖面要分开**：归档已有 Responses 解析代码，Chat Completions 则需要补充实现；这只是代码复用条件。Responses 也被 opencode、pi 等路径使用，不能写成“只解锁 Codex 一家”，provider 数量也不等于真实流量收益。后续次序应由通信问题、证据保留与样本覆盖决定，见「本地复核」第三条。

### base URL 覆盖能力

| 对象 | 配置位置 | OAuth 模式下是否生效 | 即时性 |
|---|---|---|---|
| OpenAI Codex CLI | config.toml 的 `openai_base_url` / `model_providers.<id>.base_url` | 生效（静态核对） | 需重启或用运行时参数 |
| opencode v2 | opencode.json 的 `provider.<id>.options.baseURL` | 生效（源码无鉴权分支） | 需重启 |
| dsh | settings.yaml 的 `providers.<route>.baseURL` | 未实测（推断生效） | 每请求重读，改完即生效 |
| pi | models.json 的 `providers.<id>.baseUrl` | 生效（源码核对） | 需重启 |

### harness 行为对比

| 行为 | Claude Code | Codex CLI | opencode v2 | dsh | pi |
|---|---|---|---|---|---|
| 标题生成 | 有 | 有 | 有 | 有 | 无 |
| 上下文压缩（独立摘要请求） | 有 | 有（另含远端加密压缩） | 有 | 有 | 有 |
| count_tokens 网络请求 | 有 | 无 | 无 | 无 | 无 |
| 子代理 | 有（Task 工具） | 有（带请求头标签） | 有（task 工具） | 有（进程内） | 无（扩展实现） |
| 系统提示拼接 | 单 system 块 + 提醒注入 | 分层注入（instructions/developer/user） | 数组拼接 | 拼接 + 尾部追加模式 | 单字符串 + 包裹标记 |

- 在这次静态检查中，各对象均有上下文压缩相关路径，但 pi 没有内置标题生成；不能称四家行为完全相同。固定措辞可以作为特定版本下的行为线索，不是协议事实。
- count_tokens 网络请求仅在本次对照中的 Claude Code 一侧出现；这个局部对比不构成所有客户端的通则，也不要求通用通信分析识别该行为类别。
- 并行请求和独立消息历史不足以证明子代理身份或父子关系。现有泳道依赖会话标识与派生 prompt 等特征，不能仅因同一凭据下出现并行请求就直接沿用。行为表保留为历史参考，不作为通信分析接入的验收条件。

## 可行性评估

原调研提出“补两个解析器，再给每客户端补行为识别规则”。这把两个可以独立的问题绑在一起：协议解析回答报文表达了什么，行为识别回答特定客户端为何这样组织请求。当前研究选择先限定前者，后者不再是接入前置条件。

| 问题 | 当前能支持的判断 | 尚不能支持的判断 |
|---|---|---|
| 能否把流量送到代理 | 四个对象的静态材料包含 base URL 覆盖路径 | 当前代理已经兼容其所有鉴权、压缩、传输与上游路由 |
| 协议是否足以描述通信过程 | 输入、输出、协议内工具关系、状态、用量和后续反馈可分别制定证据判据 | 不需要客户端知识就能还原全部 Agent 行为、隐藏上下文或真实副作用 |
| 当前存储能否复用 | JSONL、索引、分片等机制提供复用基础 | 当前记录等于原始完整报文，可以日后补解析器恢复所有内容 |
| 现有视图能否复用 | 请求列表和部分归一字段有复用价值 | 归一响应块后，动作账本、工具结果、泳道和快照自然全部通用 |
| 是否必须识别客户端 | 专属行为解释需要来源依据与可信度 | 来源未知就无法分析通信，或必须先复制每个 Harness 的行为分类 |

H1 的“协议证据是否足够”和“当前程序是否已实现”分别验证；本页不以静态可行性推导实现完成，限定实验与结果见[通信过程分析边界与验证](AI_通信过程分析边界与验证.md)。

## 本地复核（260919）

本节保留同日检查主干、归档项目与本机配置得到的代码事实，并按新的通信过程边界修正原先的工作量与路线推论。它不是对四个真实客户端的抓包验收。

### 一、归档成果提供解析参考，不能直接代替当前兼容性验证

- `archive/codex-wire-analyzer-260807/` 从本仓库 v0.4.9 的 commit `e38362f` 分叉，归档材料记载基于 2026-08-16 的 86 请求真实样本交付过 Codex 流量分析程序。它的《Codex Responses 报文解读》包含请求、SSE、Output item、Usage、身份与压缩等说明。
- 同日代码复核记录：协议解析模块 485 行且只依赖标准库，Codex 分类模块 642 行并依赖前者。这个归档说明解析与客户端分类可以拆开，但代码行数不是移植工作量或完整协议覆盖的指标。
- 归档针对 Codex 桌面端的接线、配置恢复与旧会话迁移方案，有其当时的前提，不能因源码同源就当成 Codex CLI 的已验证路径。四个对象的 base URL 静态材料提供了另一种接线候选，也没有证明当前程序上游路由与启动流程无需调整。
- 新边界下首先有参考价值的是协议解析与原生结构保留方式；不要求把那份 Codex 行为分类一起移植。归档从 v0.4.9 演进，而本次主干为 v0.4.43，两者数据模型仍需逐项对账。

### 二、转发、录制和归一化必须分开验收

当前实现的几个边界可从代码直接核对：

| 代码入口 | 实际行为 | 对研究的影响 |
|---|---|---|
| `src/proxy.py` 的 `forward` | 原请求 bytes 转发，但落盘前对请求体执行 JSON 解析，失败时 `body=None` | 转发成功不能证明请求内容已经保存，压缩请求也是需要单独验证的情况 |
| `src/proxy.py` 的 `_finalize` | SSE 只保存 Anthropic 聚合结果；非 SSE 的 `body_text` 只保存前 2000 字 | 当前记录不是原始响应完整副本，缺失内容不能靠重建索引恢复 |
| `src/proxy.py` 的 `_parse_sse` | 按已知 Anthropic 事件和 delta 累积内容 | 未处理事件或增量可能在进入索引前就丢失；没有解析错误不等于信息完整 |
| `src/actions.py` 与 `src/observe_trace.py` | 响应使用 `content_blocks`，工具结果仍读取 `messages[].content[]` 中的 `tool_result` | 仅把 Responses 输出映射成 text/tool_use 等块，不能自动使双向工具交互通用 |
| `src/capture_store.py` | 写入与回填调用 `classifier.index_record` | 存储容器可复用，但通信索引与客户端推断还没有独立 |

归档把 Responses 原生条目映射成 `thinking` / `text` / `tool_use` 并另存原生结构，对已有展示有参考价值。但语义归一化只应表达有明确对应关系的部分，保留协议特有内容及缺失状态；工具调用、工具结果、用量和推理摘要不能仅凭字段名字相似就视为等价。

主干索引混有通用时间、状态和摘要，也混有 Anthropic 参数、Claude Code 计费标记、身份、提醒剥除、安全审查与子代理归属。它们不应被一起提升为所有协议必填的模型。按当前 schema 机制变更索引字段，需要处理版本和旧索引重建；是否重建哪些数据取决于以后实际采用的字段设计，不在本轮预判为“多协议必然全量迁移”。

### 三、解析器次序应由证据与问题决定

- 当前主干内建 Anthropic Messages 解析，归档提供 Responses 实现参考，Chat Completions 在主干尚无解析实现。这是当前代码状态，不是全部 LLM 协议只有三个。
- 原先按“先解锁哪家客户端”排序会重复引入客户端中心的范围。当前应先列出需要回答的通信问题和各协议中的证据形状，再用有完整原始预期的样本验证；解析器数量和 provider 数量都不能代替这一步。
- 后续若实施，先验证协议证据保留、未知内容与失败状态，再选择需要支持的协议投影。Responses 可作为已有实现的参考，Chat Completions 可作为不同工具结果和流式形状的对照；本轮不排编码计划。

### 四、路径与盲区雷达有帮助，但不能担保覆盖完整

- 对选定的标准 HTTP 端点，`/v1/messages`、`/chat/completions`、`/responses` 是有用的协议线索。自定义前缀、网关改写与其他传输仍需明确配置或内容校验；路径不同不能证明整个通信链已经支持。
- 同协议下不必为每个 provider 写一套解析器，但也不能从源码中见过少数方言，推导所有 Agent 场景只会产生固定子集。请求参数可以先保真记录，响应新增通道、引用、用量形状、工具结果与流终止方式应通过样本确认。
- `classifier._unknowns` 检查已保存的请求体字段与响应内容块。它看不到 `_parse_sse` 丢弃的事件，也看不到请求 JSON 解析失败后消失的正文。因此“给三套白名单就能兜住所有方言”的结论撤回。
- 雷达可作为已保留证据上的变化提示；原始证据、解析状态与未知事件保留才是发现新协议形状的前提。当前程序尚未实现这套完整边界，不能把雷达空结果视为没有盲区。

### 五、客户端来源不再是通信分析的前置条件

- pi 对 Claude Code 某些报文特征的仿照说明：user-agent、工具大小写、beta 或提示文本都未必是唯一的客户端身份凭据。若要使用 Claude Code 专属推断，应单独记录来源依据、适用版本与不确定性。
- 对同一份协议证据，换一个未经认证的客户端标签，不应改变输入、输出、用量、错误和工具 ID 对应这些通信事实。缺少来源标签不应阻断这些问题的分析。
- 不同端口、实例或数据目录可以提供人为接线标签，双环境变量隔离也可用于实验；这种标签不是客户端身份鉴定，更不是子代理关系证明。多客户端实例隔离的实际运行能力仍需另行验证。
- 现有 CC 专属研究数据仍应避免混入未经区分的数据，但这属于特定研究集的来源管理，不能反过来要求通用通信核心必须先认出客户端。

### 六、0.5.x 聚焦协议层的分叉方向

当前研究方向是“通信事实可独立分析”，不再在“一协议一分类器”与“一个分类器装全部客户端”之间强制二选一。协议和客户端本来就是两个维度：同客户端可用多协议，不同客户端也可用同协议。既有 Claude Code 解释可以保留为有适用范围的能力，其重构方式不在本轮定案。

Agent 行为、Harness 与约束器研究全部由 `ai-harness-observability-260612` 维护，CCWA 不保留平行方案或待办。后者可能完全不使用 CCWA；普通通信查询能力不意味着约束器是预定消费者。

0.5.x 的具体分叉形式及既有功能取舍仍待实施前盘点。协议扩展如有需要，应围绕报文解析及证据表达讨论；不预设客户端行为解释层或外部约束器插件。本轮没有创建分支、修改程序或承诺插件架构。

## 风险与未验证项

- 原始证据保留：当前转发与落盘能力不同，未知 SSE、非 JSON 请求和被截断的非 SSE 响应可能无法重放。已有解析产物不能用于自证完整性。
- HTTP 之外的传输：原静态材料记录 Codex CLI 与 pi 某些路径优先 WebSocket；失败回退 SSE 是否在当前代理与具体版本上稳定工作，未用真实会话验证。不能把 HTTP catch-all 写成支持全部传输。
- 请求体压缩：原材料记载 pi 某些 SSE 路径使用 zstd；当前请求体保存流程不等于支持解压解析。隔离实验的压缩反例也不能替代该真实路径的验收。
- 不可见内容：授权刷新端点未必经过配置的模型代理，部分推理或远端上下文以加密内容或引用形式存在。缺失内容应明确未知，不能由通信摘要反推原文。
- 关联边界：协议工具 ID 可支持调用与结果对应，但重复 ID、截断历史、缺失后续请求或只传服务端引用时，关联可能不唯一或无法建立。时间顺序不能代替因果关系。
- 版本时效：逐工具材料是 2026-09-19 的静态快照，真实客户端兼容性尚未验收；合成实验不改变这一事实。后续接线前须重新核对版本和配置。
- 实现范围：当前索引、动作账本、轨迹、系统提示提取仍含客户端与协议假设；本次方向确认和文档修订不代表这些能力已经通用化。
- 本机配置：dsh 的插件命名空间与 opencode 的 cc-switch 管理可能影响接线测试。它们是后续真实客户端实验的注意项，不是本轮读取通信事实的前置依赖。

## 结论与建议的下一步

本调研保留的价值是识别接线条件、协议形状和已有实现参考。原先“补解析器 + 每客户端行为识别 = 通用 Agent 观测”的结论收窄为：研究协议中立的通信过程分析，允许客户端来源未知；Agent 层面的研究与调整不再列入 CCWA 路线。

这一方向不能由“透明代理”四个字证明已经可用。应分别检查协议证据是否足够、当前代理是否完整保留、解析器是否正确投影、分析视图是否越过证据边界。当前代码审计已经显示这几项不能合并为一个“已接入”状态。

本轮工作按 `issues/open/260919_通信过程分析独立性验证.md` 限定：不修改程序，不启动真实 Agent，不访问真实录制，不请求收费模型；通过隔离合成样本验证 H1 并补齐文档。实验判据、运行结果、反例和复跑入口集中在[通信过程分析边界与验证](AI_通信过程分析边界与验证.md)，本页不复制数字以免形成两个结果来源。

后续若进入实施讨论，建议按以下次序明确验收范围：

1. 列出通信问题与不可回答的问题，确定原始证据保存、脱敏、缺失与解析失败的表达，不先要求客户端行为分类。
2. 用独立保留的请求/响应预期，逐项核对转发、落盘和解析；未知事件或协议内容不能在进入雷达前静默消失。
3. 在选定协议范围内验证双向消息、工具调用与结果、错误和用量，并验证去掉客户端专属标记或改变来源标签不会改变通信事实。
4. 再选择实际需要的客户端和路由做真实兼容性验收；WebSocket、压缩、OAuth、服务端状态引用与协议方言分别列出覆盖情况，不从合成样本外推。
5. 按协议层边界盘点现有客户端特化能力与兼容影响，确定 0.5.x 分叉范围；Agent 行为与外部协作接口的问题交由独立项目处理。

## 参考资料

- [openai/codex 源码仓库](https://github.com/openai/codex)
- [openai/codex 移除 chat wire_api 的讨论](https://github.com/openai/codex/discussions/7782)
- [anomalyco/opencode 源码仓库](https://github.com/anomalyco/opencode)
- [opencode v2 provider 文档](https://opencode.ai/v2/docs/providers/)
- [opencode 配置 schema](https://opencode.ai/config.json)
- [deepseek-ai/deepseek-harness 源码仓库](https://github.com/deepseek-ai/deepseek-harness)
- [earendil-works/pi 源码仓库](https://github.com/earendil-works/pi)
- pi 的 provider 与自定义 provider 文档随 npm 包分发（@earendil-works/pi-coding-agent 的 docs 目录）。
- dsh 的 README 与各插件说明随 npm 包分发（@deepseek-ai/dsh 及 ~/.dsh/profiles 下的子包）。
