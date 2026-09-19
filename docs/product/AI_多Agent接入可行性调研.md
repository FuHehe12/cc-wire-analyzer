# 多 Agent CLI 接入可行性调研

| 项 | 内容 |
|---|---|
| 状态 | 调研完成并经本地复核；方向已挂 0.5.x，本轮不实施 |
| 日期 | 2026-09-19（同日二轮本地复核，见「本地复核」一节） |
| 调研对象 | OpenAI Codex CLI、opencode v2、DeepSeek Harness（dsh）、pi |
| 调研方式 | 开源源码与官方文档的静态核对，辅以本机已安装版本的只读检查；未做实际抓包验证 |
| 姊妹问题 | 本工具当前只解析 Anthropic Messages 格式，本调研回答「扩展到其他 agent CLI 需要什么」 |
| 决策记录 | 立项与落盘 `issues/closed/260919_多Agent接入可行性调研.md`；复核与订正 `issues/open/260919_多Agent接入方案复核.md` |

> **两类结论要分开读**：「逐工具调研结果」「横向对比」「可行性评估」三节是四个并行子代理读开源源码得出的**静态核对**结论。「本地复核」一节是同日对照本仓库代码与本机配置做的**二轮实证**，其中若干条订正了上面的估计——正文相应位置已就地标注。

## 摘要

- 四个调研对象的 harness 层行为高度相似：标题生成、上下文压缩、子代理派生、系统提示拼接这四件事家家都有，差别只在各自的实现细节。
- 四个对象全部提供官方支持的上游地址配置（base URL 覆盖），都可以把模型流量指到本地代理，不需要修改客户端代码。
- 在 wire 协议层面，Chat Completions API、Responses API、Anthropic Messages API 三种协议覆盖了四个对象的绝大多数配置；本工具已有 Anthropic Messages 解析器，补两个 OpenAI 系解析器即可覆盖主流场景。其中 Responses 那个有可移植的现成实现，见「本地复核」第一条。
- 主要技术障碍有两个：OpenAI Codex CLI 与 pi 在订阅模式下默认优先使用 WebSocket 传输；pi 的部分链路对请求体使用 zstd 压缩。两者都有已知的规避配置，但均未经实测。
- pi 在使用 Claude 订阅 OAuth 鉴权时，会在 wire 上伪装成 Claude Code 客户端；这意味着现有的 Anthropic Messages 解析器很可能无需改动即可解析这部分流量，但也意味着无法在报文层把它与真的 Claude Code 区分开。
- 复核后工作量重心与上面的估计不同：录制与界面层确实几乎白拿，真正的大头是索引与分类层——现有索引结构是照着 Claude Code 一家的自我标记长出来的，通用化要先决定这套东西是保留为专属分支还是抽象掉。方向已挂 0.5.x，本轮不实施。

## 背景与目的

- 本工具目前的定位是 Claude Code 专用的链路级流量分析器：把 `ANTHROPIC_BASE_URL` 指到本地代理，透明录制 Claude Code 与上游的全部 HTTP 请求和响应。
- 录制层（代理转发）本身与格式无关，任何 HTTP 流量都能录下来；但理解层（内容块解析、流式聚合、行为分类）是按 Anthropic Messages API 的格式实现的。
- 用户提出问题：如果补充 OpenAI 的两种协议格式，是否可以用同一套「代理录制 + 格式解析 + 行为识别」的方法监控其他 agent CLI，从而避免对每个客户端做侵入式改造。
- 本调研选取四个有代表性的 agent CLI，逐一回答三组问题：它用什么 wire 协议、能否把上游指到本地代理、它的 harness 行为在 wire 上长什么样。

## 调研范围与方法

- 调研对象是四个开源 agent CLI：OpenAI Codex CLI、opencode v2、DeepSeek Harness（启动命令 `dsh`）、pi。
- 结论来自三方证据的交叉核对：GitHub 源码、官方文档、本机已安装版本的只读检查（配置文件结构、命令行帮助）。
- 遵守只读纪律：没有启动任何 agent 会话，没有抓取真实流量，没有修改任何配置。
- 因此全部结论属于静态核对结果；每条带有「未实测」标记的项，都需要后续用真实流量验证。
- 版本与时效：核对发生在 2026-09-19；各对象版本见对应小节。这四个项目迭代都很快，字段名与协议细节可能随版本变化。

## 术语约定

- **harness**：指 agent CLI 中包裹模型的执行框架，负责拼装系统提示、执行工具、管理上下文。这是社区已建立的叫法。
- **wire 协议 / wire 格式**：指客户端与模型服务之间 HTTP 报文的具体格式。这也是社区已建立的叫法。
- **MITM 代理（man-in-the-middle proxy）**：指位于客户端与真实服务之间、两头都冒充对方的中间程序。本工具的录制代理属于这一类。
- **SSE（Server-Sent Events）**：指 HTTP 长连接上服务器逐块推送事件的流式传输方式，模型流式响应的主流载体。
- **base URL 覆盖**：指通过配置把客户端请求的 API 根地址改指到别处（例如本地代理）。各家配置项的字面写法不同（`baseURL`、`base_url`），本文统一称为 base URL 覆盖。
- **OAuth 订阅模式**：指用 ChatGPT、Claude Pro 等订阅账号登录获得访问权的模式，与直接填 API key 的模式相对。

## 现有架构回顾

- 本工具分三层：录制层做透明转发与字节级落盘；理解层把字节解析成内容块、停止原因与用量；行为识别层再把请求归类为主对话、标题生成、上下文压缩、子代理等种类。
- 三层中只有理解层与行为识别层依赖具体格式和具体客户端；录制层与存储、界面、快照对比、分析接口都不依赖。

```mermaid
flowchart LR
    A["agent CLI<br/>（Claude Code 等）"] -->|"HTTP 请求（base URL 指向本地）"| P["本地 MITM 代理"]
    P --> B1["录制层<br/>透明转发 + 字节级落盘"]
    P -->|"原样转发"| U["上游模型服务"]
    B1 --> B2["理解层<br/>按 wire 协议解析内容块与流式事件"]
    B2 --> B3["行为识别层<br/>归类主对话 / 标题 / 压缩 / 子代理"]
    B3 --> V["界面、快照对比、分析接口"]
```

## 逐工具调研结果

### OpenAI Codex CLI

- 身份：OpenAI 官方开源的编码 agent，源码在 github.com/openai/codex，以 Rust 为主，Apache-2.0 协议。核对时本机版本为 0.149.0，npm 最新稳定版为 0.155.1。
- wire 协议：只使用 OpenAI Responses API 一种协议。配置 `wire_api = "chat"` 已于 2026 年 2 月移除，现在配置即报错。
- 请求形态：每个请求都携带完整对话历史（`store=false` 无状态模式），单个请求自包含，这对录制分析非常友好。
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
- **复核订正**：本调研原将 Responses 解析器列为「待建」，遗漏了工作区自身的归档成果——`archive/codex-wire-analyzer-260807/` 是从本仓库 v0.4.9 分叉出去的 codex 流量分析器，已有基于 86 请求真实样本的 Responses 解析实现与报文解读文档。详见「本地复核」第一条。

### opencode v2

- 身份：Anomaly 公司（原 sst 组织）的开源编码 agent，源码在 github.com/anomalyco/opencode，TypeScript 项目。核对时本机版本为 v2.0.8。
- wire 协议：按 provider 而定，同一工具下多种并存。模型目录里有 222 个 provider：大多数走 Chat Completions API（含智谱编码套餐、DeepSeek、OpenRouter 等），少数走 Responses API、Anthropic Messages API、Gemini 或 Bedrock Converse。
- 版本过渡期注意：v2 正在从 Vercel AI SDK 迁移到自研 LLM 层，新旧两套配置键在当前版本并存；旧写法在 v2.0.8 上仍正常工作，新写法的完整行为未逐项验证。
- base URL 覆盖：`opencode.json` 的 `provider.<id>.options.baseURL` 是官方一等能力，源码注释明确支持「经代理或网关路由」的场景。OAuth 模式只影响 token 获取，模型请求端点仍可被覆盖。
- **本机注意（260919 复核）**：本机的 `opencode.json` 由 cc-switch 管理，会被程序化改写、快照写回旧值。手工改的 baseURL 可能在下次切换时被吃掉，且失败是静默的——实测前要确认这一条，否则会误判成「覆盖不生效」。
- harness 行为：
  - 标题生成存在，且 wire 特征极易识别：system 为空、不带工具、首条消息是固定的「Generate a title for this conversation」句式。
  - 上下文压缩存在，使用固定的结构化模板（目标、细节、工作状态等小节），是主对话之外的独立请求。
  - 没有 count_tokens 类网络请求，上下文管理用本地估算。
  - 子代理通过 task 工具实现，每次调用创建独立会话；结果以带任务标记的文本回传主会话。
  - 系统提示按环境、AGENTS.md、MCP 说明、技能清单的顺序拼成数组随请求发送。
- 唯一的非 HTTP 链路是个别 provider（GitLab Duo）走 WebSocket，属于边缘场景。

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
- 关键发现：pi 在使用 Claude 订阅 OAuth 鉴权时会在 wire 上伪装成 Claude Code——使用同一个 OAuth client id、同样的 `anthropic-beta` 请求头，并把工具名改写成 Claude Code 的大小写规范。这部分流量用现有的 Anthropic Messages 解析器很可能直接可解析。
- **复核加重（260919）**：上一条原写作「行为分类会把它们误标成 Claude Code」，这个说法偏轻。现有判别能抓到的信号（计费头、user-agent、`x-claude-code-agent-id`）pi 要么也有要么也像，后果不是多一类标错，而是**污染 Claude Code 自己的数据集**——本工具现有全部分析的前提都是「这批是 Claude Code 的流量」。详见「本地复核」第五条。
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

- 三种主流协议（Chat Completions、Responses、Anthropic Messages）覆盖四个对象的绝大多数配置。
- Gemini 与 Bedrock 属于少数路径，可以留到有实际需求时再补。
- **三套栈而非四个对象（260919 复核）**：dsh 的非 DeepSeek 路由与 pi 共用同一个 `pi-ai` 库，所以四个调研对象实际是三套栈——codex（Responses）、pi-ai 系（pi + dsh 大部分）、opencode 自研层。解析器覆盖面比上表看起来更集中，属利好。
- **性价比与难度倒挂（260919 复核）**：按「一个解析器解锁多少客户端」排，跟「好不好写」正好相反。Responses 白拿归档的 485 行，但只解锁 codex CLI 一家；Chat Completions 要从零写，却覆盖 opencode 222 个 provider 的大多数、dsh 自家 DeepSeek 路由与 pi 的主力路径。先做哪个未定案，两种次序的理由见「本地复核」第三条。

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

- 对比结论一：压缩与标题生成是四家共有的 wire 可识别行为，识别方法都是「固定模板句或特征参数的小请求」。
- 对比结论二：count_tokens 探测是 Claude Code 独有的习惯，其余四家都用本地估算；迁移时这套分类直接跳过即可。
- 对比结论三：子代理在 wire 上都表现为同一凭据下并行的独立消息流，本工具现有的泳道（lane）模型可以直接沿用，各家的识别签名不同。

## 可行性评估

本节是静态核对阶段的估计。其中「录制层零改动」与「内部数据模型可以映射」两条经 260919 本地复核后需要修正，逐条对账见下一节。

- 录制层：零改动。现有代理是 catch-all 透明转发，与格式无关，把任何一个对象的 base URL 指过来即可录制。
- 存储与界面层：基本复用。捕获列表、请求详情、时序图、快照对比、分析接口都围绕「一条请求-响应记录」工作，不依赖具体格式。
- 理解层：需要新增两个解析器，分别对应 Chat Completions API 与 Responses API。两个协议的语义元素与 Anthropic Messages 几乎一一对应（tool_calls 对应 tool_use、function 定义对应 tools、reasoning 对应 thinking），内部数据模型可以映射。参考实现已经存在：四个对象的开源代码里都有完整的 SSE 事件处理逻辑可供对照。
- 行为识别层：每个客户端一本「行为识别规则」，但每本都很薄，且约一半词条是共享概念（压缩等于独立摘要请求、标题等于极小请求）。pi 伪装 Claude Code 的发现意味着它的 Anthropic 流量可能连行为识别都能部分复用。

## 本地复核（260919 二轮）

上面的调研由四个并行子代理读开源源码完成，没有对照本仓库代码。本节是同日对照本仓库 v0.4.43 主干、归档项目与本机配置做的二轮实证，订正了若干条估计。

### 复核方式

- 全程只读：没有启动任何 agent 会话，没有改任何客户端配置，没有跑真实流量。
- 证据来自三处：归档项目 `archive/codex-wire-analyzer-260807/` 的源码与文档、本仓库 v0.4.43 主干源码（`src/proxy.py`、`src/classifier.py`、`src/capture_store.py`）、本机客户端配置文件的只读检查。
- 因此本节结论属于代码对账结果，仍未经真实流量验证；性质与上面的静态核对相同，只是对账对象从开源仓库换成了本仓库自己。

### 一、调研遗漏了工作区自身的归档成果

- 四个子代理全部在读 GitHub 开源源码，没有检索工作区的归档区，于是把 Responses 解析器列为「待建」。
- 实际上 `archive/codex-wire-analyzer-260807/` 就是从本仓库 v0.4.9 的 commit `e38362f` 分叉出去的 codex 流量分析器，基于 2026-08-16 的 86 请求真实样本，已交付可用程序。
- 它带一份完整的《Codex Responses 报文解读》，覆盖请求结构、关键请求头、Responses SSE、Output item、Usage 与耗时、session/thread/turn/subagent、压缩与透明性、如何判断协议发生变化。
- 它的解析层与拦截层完全解耦：归档项目内的协议解析模块共 485 行且只引用标准库、零项目内依赖，配套的 codex 行为分类模块共 642 行、只依赖前者与标准库。
- **可复用的只有解析转换那一层**。归档项目是为 codex 桌面版做的，桌面版没有官方 base URL 覆盖，所以它的重头戏在「怎么把流量弄进来」——改配置文件打补丁、记录被覆盖的原值、关闭时结构化摘除、把被改坏 provider 的老会话迁回。这套拦截机制的前提是「客户端不配合」。
- 本调研的四个对象全部官方支持 base URL 覆盖，采集侧只需改地址，那套拦截机制一行都用不上。可复用的部分（1127 行）正好是本文标「待建」的那层，不可复用的拦截层正好对应本文标「零改动」的录制层。
- 残余不确定有两条：归档测的是 codex 桌面版而本文写的是 codex CLI，两者共用同一个配置文件、协议同源，但不能直接画等号；归档从 v0.4.9 分叉，主干已到 v0.4.43，中间漂了 34 个小版本，数据模型的对齐成本见下一条。

### 二、数据模型三层里只有中间一层对得上

本文开头那张三层图是概念分层，代码里不是这么分的。主干没有独立的协议解析层——Anthropic 的流式解析住在 `src/proxy.py` 的录制逻辑内部。归档分叉做了一次主干至今没做的重构，把协议解析剥成独立模块并由一个判别函数分流。

```mermaid
flowchart TB
    subgraph NOW["主干 v0.4.43（单协议内建）"]
        P1["proxy.py<br/>转发 + Anthropic SSE 解析"] --> I1["classifier.index_record<br/>索引 + 分类（1627 行）"]
    end
    subgraph FORK["归档分叉（协议已剥离）"]
        P2["proxy.py<br/>只转发"] --> W["wire_protocol.py<br/>protocol_for 分流 + 解析"]
        W --> I2["classifier.py<br/>Anthropic"]
        W --> I3["codex_classifier.py<br/>Responses"]
    end
```

逐层对账结果：

- **归一块对得上，而且是故意对上的**。归档的 Responses 解析把原生条目归一成 `thinking` / `text` / `tool_use` 这套 Anthropic 块格式，同时另存一份原生结构（双轨保真）。主干提摘要、数工具调用、动作账本、轨迹视图与界面全都吃这套归一块，接上即白拿。
- **索引字段对不上，而且是大头**。主干索引里约二十个字段是 Claude Code 专属：身份类（从系统文本抠出的计费头、入口标记、官方子代理实例 ID、客户端版本、agent 指纹）、Anthropic 协议类（beta 特性、思考预算、努力档位与输出格式、上下文管理开关、停止序列数、最大 token 的字段名差异）、Claude Code 行为类（剥除提醒注入、安全审查的四个字段）。换个客户端这些全是空，不是改字段名能解决的——它们背后是「Claude Code 这个客户端怎么标记自己」的整套约定。
- **行为分类这条路归档已经试过并否决了合并**。`wire_protocol.py` 的头部注释写明：Responses 与继承来的 Anthropic Messages 解析器刻意保持分离，避免两边的协议事实悄悄互相渗透。它没有去改主干的分类器，而是另写一份平行放着。
- 因此本文「两个协议的语义元素几乎一一对应，内部数据模型可以映射」这句需要收窄：**浅层（内容块）可以映射，深层（身份与行为签名）映射会互相污染，必须分开**。证伪它的是同一代码库的分叉。
- 连带成本：主干的索引 schema 版本号是静态字段集的版本号，改字段集必须同步递增否则旧索引不重建。多协议必然改字段集，会触发一次全量索引重建。

### 三、三个解析器，性价比与难度倒挂

- 协议是三个不是两个：Anthropic Messages（已有）、OpenAI Responses（归档有现成）、OpenAI Chat Completions（从零）。
- 成本最低的 Responses 只解锁 codex CLI 一家，而 codex 恰恰是归档项目已经趟过的地方；成本最高的 Chat Completions 覆盖面最广。
- 两种推进次序各有理，本轮未定案：先写 Chat Completions 解锁流量最多，但没有架构先例可循；先移植 Responses 可以用现成代码低成本验证「三层分流」这套架构跑不跑得通，再拿验证过的架构去写 Chat Completions。
- 后者的价值是验证架构而不是解锁流量，这两件事在排期时不能混着算。

### 四、三条收敛：难度比静态核对估的低

本文对接入难度的估计偏高，复核确认以下三条收敛成立。

- **协议判别靠地址就够**：`/v1/messages`、`/chat/completions`、`/responses` 三个路径互不重叠，请求体结构判别退成兜底校验即可。原先担心的「Chat Completions 与 Anthropic Messages 的请求体顶层都有 messages 数组」在有路径的前提下是次要问题。
- **agent 场景只用 Chat Completions 的一个子集**：实际吃到的是模型名、消息数组、工具定义、工具选择、流式开关与最大 token，响应侧是增量块、工具调用、结束原因与用量。各 provider 自定义的大头（logprobs、随机种子、采样参数、响应格式花样）是**请求参数而不是响应结构**，解析器不需要理解，原样记录即可。真正会打到解析器的方言只有一类——响应侧多出来的内容通道，目前已知的是 DeepSeek 路由的思考字段与流终止哨兵的约定差异，数量是个位数级别，不是 222 个 provider 级别。据此下调 Chat Completions 的长期维护成本估计。
- **方言增量可以交给现有的盲区雷达**：主干的未知维度检测已经是「白名单之外全部记录」，未知的请求体字段、块类型、块内字段与工具都会自动进入索引，且每条带一段内容片段，好让分析 Agent 不必回头再捞原始记录就能判断。换协议时只需给每个协议配一套自己的已知集合，机制与聚合接口原样复用；三套白名单各管各的，本身就满足「协议事实不互相渗透」这条要求。

### 五、仍然硬的问题：客户端来源识别

- 上面「pi 伪装成 Claude Code」那条的后果比原文写得重：它用的是同一个 OAuth client id、同样的 beta 请求头，工具名也改写成 Claude Code 的大小写规范，现有判别能抓到的信号它要么也有要么也像。
- 后果不是多一类标错，而是**污染 Claude Code 自己的数据集**——本工具现有全部分析的前提都是「这批是 Claude Code 的流量」。
- 这条不受「不同协议地址不同」的解决：pi 走 Anthropic 路由时路径就是 `/v1/messages`。
- 候选解法是不在报文层识别，改为**按实例隔离**：不同客户端指到不同端口、不同数据目录，来源由「谁指过来的」决定而不靠猜报文。该机制项目已有（原为隔离测试用的双环境变量隔离），拿来当多客户端的分流骨架是顺的，但未验证。

### 六、真正的决策点在索引与分类层

- 工作量重心跟本文原先的估计不同：录制与转发确实近乎零改动，但录制层内嵌的那段 Anthropic 解析要剥出来做分流；Responses 解析有现成可移植实现；**索引与分类才是大头**；界面、存储与分析接口确实复用，前提是归一块这个对接点守住。
- 决策不是「要不要补解析器」，而是索引与分类这层怎么摆，两条路：**平行**（一协议一套分类器，互不干扰，归档已验证可行，代价是共性逻辑重复、轨迹与泳道要各建一套）；**分流**（抽象出协议层，索引函数按协议走分支，共享轨迹与泳道，代价是主干 1627 行的分类器要做一次不小的重构，且要抗住归档警告的互相渗透）。
- 「从 Claude Code 专用走向通用 agent 观测」的实质也在这里：不在于多认识几个客户端，而在于**现有索引结构是照着 Claude Code 一家的自我标记长出来的**，通用化必须先决定这套东西是保留为专属分支还是抽象掉。
- 插件化方言支持的方向成立，但时机不对：插件接口是契约，定了难改，而目前只有一个半解析器（Anthropic 尚未独立、Responses 是另一仓库的半成品、Chat Completions 一行没有），从一个半样本长不出正确的接口形状。雷达增量本身就是插件化的前置调研——先让三套白名单跑起来，雷达会持续吐出实际遇到了哪些方言、长什么样、多久出现一次，那份真实数据才能回答插件该暴露什么钩子。此外索引 schema 版本号是静态字段集的版本号，插件若能往索引里加字段，这套版本机制要重新设计，这部分成本不在「写个插件加载器」里。

## 风险与未验证项

- WebSocket 传输：Codex CLI 内置 provider 与 pi 的 Codex 订阅模式默认优先 WebSocket。HTTP 代理会先见到一次失败的升级请求再等来 SSE 回退；能否稳定工作未实测。规避方向是配置自定义 provider 或强制 SSE，均未实测。
- zstd 请求体压缩：pi 的 Codex 订阅 SSE 路径请求体带 zstd 压缩，代理需要解压后才能解析。未实测。
- OAuth 刷新流量不可录制：pi 与 Codex CLI 的授权端点是源码常量。这只影响刷新请求，不影响模型请求。
- 推理内容加密：Codex CLI 的推理原文以加密字段回传，监控端只能看到摘要。这是协议设计使然，不是实现缺陷，无法绕过。
- 版本时效风险：四个项目迭代都很快，dsh 处于 developer preview 并明确警告破坏性变更；本调研的字段名与行为签名以 2026-09-19 的版本为准，过期后需重新核对。
- 静态核对的局限：全部 wire 结论来自源码与文档阅读，未经真实流量验证。下一步的实测（见下节）应优先于任何编码工作。本地复核一节把对账对象换成了本仓库代码，但同样没跑过真实流量。
- 产品定位影响：接入多客户端意味着工具从「Claude Code 专用」走向「通用 agent 观测」，名称与 README 的口径需要同步调整。
- 客户端来源识别（260919 复核补）：pi 使用 Claude 订阅时在报文层与 Claude Code 无法区分，会污染 Claude Code 自己的数据集。候选解法是按实例隔离而非靠报文特征，未验证。详见「本地复核」第五条。
- 索引 schema 迁移（260919 复核补）：主干索引的版本号对应一套静态字段集，多协议必然改字段集，会触发一次全量索引重建。历史录制的重建耗时未测。
- 系统提示位置假设（260919 复核补）：dsh 把系统提示追加到消息尾部以配合 KV cache，而主干取的是请求体顶层的系统字段。碰上 dsh 流量会取到空，而系统提示的首段摘要、agent 指纹、计费信息提取三处都挂在这个假设上。这不是换个指纹句的问题，是一条结构假设被打破。
- 本机配置与文档写法的出入（260919 复核补）：dsh 的实际键路径带插件命名空间前缀，opencode 的配置文件由 cc-switch 管理可能被写回旧值。两条都会让第一轮实测误判成「覆盖不生效」，各见对应小节。

## 结论与建议的下一步

- 结论：用「补充两个 OpenAI 系解析器 + 每客户端一套行为识别规则」的方式接入这四个对象，技术上是可行的。经本地复核后工作量重心要修正——录制与界面层确实几乎白拿，Responses 解析器有可移植的现成实现，**真正的大头是索引与分类层**，因为现有索引结构是照着 Claude Code 一家的自我标记长出来的。
- 综合复核结论，难度评估整体下调一档：Chat Completions 的方言不是无底洞、协议判别有地址可依、方言长尾有盲区雷达接住。三条原先看着硬的问题里，只剩客户端来源识别还是硬的。
- **排期决定（260919）**：本项目定位与索引结构都要随之重构，属于大改动，方向挂到 0.5.x 再讨论，本轮只做调研与复核，不动代码。决策与待定问题记在 `issues/open/260919_多Agent接入方案复核.md`。

### 0.5.x 启动时的建议次序

- 第一步仍是零成本实测，先于任何编码：挑一个对象把一条 provider 路由指到现有代理上，录制一轮真实会话，观察 catch-all 录制与现有界面缺什么。实测结果应反过来定义新解析器的需求，而不是对着 API 文档闭门写。
- 挑对象时注意本机情况：opencode 的配置文件由 cc-switch 管理、dsh 的键路径带插件命名空间前缀，两条都可能让第一轮实测误判成「覆盖不生效」。
- 实测 Codex CLI 前要先配自定义 provider 关闭 WebSocket，否则第一轮录制会只见到失败升级。
- 实测 pi 时优先用 Anthropic Messages 路由，验证「伪装成 Claude Code」的流量能否被现有解析器直接消化，同时确认实例隔离能否顶替报文层的来源识别。
- 编码阶段的次序建议是：三套已知集合（白名单）→ 雷达跑真实流量 → 看方言实际长什么样 → 再决定要不要做插件接口。中间那步的产出正好也是「要不要继续投」的判断依据。
- 先移植 Responses 还是先写 Chat Completions，取决于这一轮想先拿到什么——验证架构选前者，解锁流量选后者。这一项留待 0.5.x 开工时定。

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
