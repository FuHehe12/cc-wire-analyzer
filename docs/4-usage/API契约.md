# API 契约（cc-wire-analyzer）

> 本文说明的是 0.4.43 这一版软件。0.5 的接口正在按「先摘要、再部分、再全文」重新设计，见 [Agent 接口梳理](../2-design/Agent接口梳理.md)；每个功能 0.5 要做成什么样见功能台账。
>
> 读者：改前端、写 agent 脚本、或对接这个工具的人和 AI。**触发时机：要调某个端点之前**。
> 本篇是**端点 / 字段 / 枚举的唯一出处**：后端按此实现，前端与 agent 按此调用，改一侧要改两侧。
> `tools/checks/doc_audit.py` 机器对账「代码里有的端点这里有没有」。
> 配套：[AI_USAGE.md](AI_USAGE.md)（怎么用 agent 驱动它，比本篇更新得勤）/
> [界面导览.md](界面导览.md)（这些数据在界面上长什么样）/
> [开发约定.md](../3-development/开发约定.md)（改代码时不能破什么）。

所有 UI 路由前缀 `/api/`（代理 catch-all 不碰这个前缀）。返回 JSON，UTF-8，
响应头显式带 `charset=utf-8`（260909 补）。

**Windows 上读到乱码，八成不是响应的问题**（260909 实测）。JSON 响应体是 `\uXXXX` 转义的
**纯 ASCII**（实测 `/api/dag` 119 KB、非 ASCII 字节 0），按 GBK 还是 UTF-8 解出来完全一样。
乱码出在**客户端把解析后的中文打到本地码页的控制台**。解法在调用侧：PowerShell 先
`[Console]::OutputEncoding=[Text.Encoding]::UTF8`，Python 用 `python -X utf8` 或
`sys.stdout.reconfigure(encoding="utf-8")`。`charset=utf-8` 该补还是补了（`/api/ai-guide`
的 markdown 本来就带），但它治不了这个症状。

---

## 1. 代理控制

### `POST /api/proxy/start` — 启动代理

启动本地代理 server + 备份 settings.json + 改写 BASE_URL 指向本地。

**请求**：无 body（或 `{}`）

**响应** `200`：
```json
{
  "running": true,
  "listen": "http://127.0.0.1:5051",
  "upstream": "https://api.anthropic.com",
  "backup_created": "~/.cc-wire-analyzer/backups/settings.json.20260705-224300"
}
```

孤儿恢复信息（上次崩溃未恢复、本次启动自愈）走 `GET /api/proxy/status` 的
`orphan_recovered_at_startup` 字段，只在 startup 时存在，start 接口不再返回死字段。

**响应** `409`（已在运行）：
```json
{ "running": true, "listen": "...", "error": "already_running" }
```

**响应** `500`（启动失败，settings.json 未被改）：
```json
{ "running": false, "error": "no_listen_port|patch_failed", "detail": "..." }
```

### `POST /api/proxy/stop` — 停止代理

停 server + 恢复 settings.json BASE_URL。

**响应** `200`：
```json
{ "running": false, "restored_to": "https://api.anthropic.com" }
```

### `GET /api/proxy/status` — 当前状态

```json
{
  "running": true,
  "listen": "http://127.0.0.1:5051",
  "upstream": "https://api.anthropic.com",
  "original_base_url": "https://api.anthropic.com",
  "started_at": "2026-07-05T22:43:00",
  "backups_count": 3,
  "orphan_recovered_at_startup": null,
  "write_errors": { "count": 0, "last": null, "idx_count": 0, "idx_last": null },
  "external_change": null
}
```

- `orphan_recovered_at_startup`：若非 null，说明上次崩溃未恢复、本次启动已自动恢复，UI 应弹提示。
- `write_errors`（260713）：主文件写失败计数 + 索引写失败计数（独立）。非零说明磁盘满/权限/文件
  被锁。代理不阻塞转发，但 UI 必须告警（"界面在跳盘上没字节"的静默数据丢失防护）。
- `external_change`（260717）：`null` 或 `{at, current, was_listen, original, detected_at}`。
  非 null 说明 cc-switch 或用户改了 BASE_URL，本工具已降旗（不再认为自己在 patch 态），
  UI 应提示"外部接管，点重新接管收编新上游"。

> **自检**：加新代理状态字段时，必须同步更新 `_proxy_state()` 函数（`src/app.py`）+ 此契约
> + `docs/4-usage/AI_USAGE.md` 的 status 表 + 前端 `templates/index.html` 的 `refreshStatus()` 渲染。

### `GET /api/settings/upstream-history` — 上游配置历史

最近 5 套**真实上游**的 `ANTHROPIC_*` env 组合 + 当前是否处于「本机死地址」病态。

```json
{
  "ok": true,
  "max_items": 5,
  "items": [
    {
      "id": "b65d7c60",
      "at": "2026-08-07T14:22:03",
      "seen": 3,
      "base_url": "https://open.bigmodel.cn/api/anthropic",
      "keys": ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_DEFAULT_OPUS_MODEL"],
      "env": {"ANTHROPIC_AUTH_TOKEN": "glm…1234", "ANTHROPIC_BASE_URL": "https://…", "ANTHROPIC_DEFAULT_OPUS_MODEL": "glm-5.2[1M]"},
      "has_token": true,
      "current": false,
      "token_match": true
    }
  ],
  "current": {"base_url": "http://127.0.0.1:5051", "is_local": true, "is_self": true,
              "recording": false, "needs_fix": true, "in_history": null}
}
```

- `id`：键值组合的内容指纹（sha1 前 8）。同一套配置反复切换只占一条。
- `base_url` 为 `null` = 官方订阅态（**根本没有 BASE_URL 键**），前端出专门文案，不要显示 "null"。
- `env`：**凭据类键已脱敏**（`前3…后4`），明文永不出接口。模型映射等非凭据键原样。
- `token_match`：凭据与当前配置相同但组合不同 = **同一个供应商的干净版本**，前端默认选中它。
- `current.recording`：代理是否正在 patch 态。前端据此决定「当前 BASE_URL」那行显示内存里的
  原上游（录制中）还是文件真值（未录制）。代理从未成功启动过时内存快照是空的。
- `current.needs_fix`：当前 BASE_URL 是本机地址**且代理没在录制** → 中了"本机地址被固化进
  切换工具的 profile"这个病（录制期间 cc-switch 保存 profile 所致，见 `docs/4-usage/AI_USAGE.md`
  「与 cc-switch 等配置工具共存」）。代理正在录制时本机地址是正常的，此字段为 `false`。

### `POST /api/settings/upstream-restore` — 一键还原

**请求**：`{"id": "b65d7c60"}`

把 settings.json 的 `ANTHROPIC_*` 命名空间**全量对齐**到该快照：删掉当前有而快照没有的键，
写入快照里的全部键。`OTEL_*`/`permissions`/`model` 等一律不动，行尾符保持原样，写前自动备份。
空集快照 = 把 `ANTHROPIC_*` 删干净，回到官方订阅原状。

**响应** `200`：
```json
{ "ok": true, "id": "b65d7c60", "base_url": "https://open.bigmodel.cn/api/anthropic",
  "added": [], "updated": ["ANTHROPIC_BASE_URL"], "removed": [],
  "backup": "~/.cc-wire-analyzer/backups/settings.json.20260807-234149.353",
  "current": {"needs_fix": false, "...": "..."} }
```

**错误**：`400 missing_id` / `404 not_found`（只接受本机采集过的 id，不接受任意 URL/token）/
`409 proxy_running`（录制中，此时 BASE_URL 本就该是本机地址）/ `400 self_reference` /
`500 write_failed`。失败路径一律**不碰 settings.json**。

---

## 2. 捕获列表

### `GET /api/captures?date=YYYY-MM-DD&limit=200&offset=0` — 列表

**查询参数**：
- `date`（可选，默认今天）：捕获日期，对应文件 `captures/<date>.jsonl`
- `limit`（默认 200，最大 1000）
- `offset`（默认 0，分页）

**响应**：
```json
{
  "date": "2026-07-05",
  "total": 42,
  "items": [
    {
      "id": "req_a1b2c3d",
      "ts_start": "2026-07-05T22:43:12.345",
      "method": "POST",
      "path": "/v1/messages",
      "model": "glm-5.2",
      "status": 200,
      "ttft_ms": 340,
      "total_ms": 4521,
      "usage": { "input": 12340, "output": 567, "cache_read": 8000, "cache_creation": 0 },
      "stop_reason": "end_turn",
      "has_error": false,
      "summary": "用户问：帮我写一个..."   // 前 80 字摘要（assistant 首条 text）
    }
  ],
  "dates_available": ["2026-07-05", "2026-07-04"]
}
```

### `GET /api/captures/<id>` — 单请求详情

**响应** `200`：完整记录（见落盘结构）。
```json
{
  "id": "req_a1b2c3d",
  "ts_start": "...", "ts_end": "...",
  "method": "POST",
  "path": "/v1/messages",
  "upstream": "https://api.anthropic.com/v1/messages",
  "request": {
    "headers_safe": { "content-type": "...", "anthropic-version": "...", "authorization": "<redacted>", "user-agent": "..." },
    "body": {
      "model": "glm-5.2",
      "max_tokens": 32000,
      "system": [ {"type":"text","text":"...","cache_control":{"type":"ephemeral"}}, ... ],
      "tools": [ ... ],
      "messages": [ {"role":"user","content":[...]}, ... ],
      "metadata": { "user_id": "..." },
      "stream": true
    }
  },
  "response": {
    "status": 200,
    "headers_safe": { ... },
    "ttft_ms": 340,
    "total_ms": 4521,
    "stop_reason": "end_turn",
    "usage": { "input": 12340, "output": 567, "cache_read": 8000, "cache_creation": 0 },
    "content_blocks": [
      {"type":"thinking","text":"..."},
      {"type":"text","text":"..."},
      {"type":"tool_use","id":"toolu_xxx","name":"Read","input":{...}},
      {"type":"compaction","content":"..."}
    ],
    "chunks_count": 42
  },
  "error": null
}
```

**可选响应字段**（只在相应情况下出现，消费方不能假设一定有）：

| 字段 | 何时出现 | 含义 |
|---|---|---|
| `stop_sequence` | `stop_reason == "stop_sequence"` | 命中的是哪个停止序列。安全分类器的残缺输出（`<severity>8`）就是被它截断的 |
| `decode_error` | 响应体解压/解码失败 | 失败原因（`missing_codec:br` / `unknown_encoding:…` / `decompress_failed:…` / `utf8_decode_failed`）。**出现它就意味着同一条记录的 `body_text`/`usage`/`content_blocks` 不完整**：不是上游没返回，是我们没解出来 |

`content_blocks` 的 `type` 取值随上游协议扩展，不是封闭枚举。目前见过：`text` / `thinking` /
`tool_use` / `tool_result` / `server_tool_use` / `web_search_tool_result` / `compaction`。

`error` 非 null 时：
```json
{ "error": { "kind": "connect|timeout|http_error|upstream_4xx|upstream_5xx|stream_error", "status": 502, "body_snippet": "..." } }
```

> ⚠️ `stream_error` 的 `status` 是 **200**，错误藏在 SSE 帧里，HTTP 层看不出来。
> **判断一条请求是否失败必须看 `error`/`has_error`，不能只看 status**。

### `GET /api/captures/stream` — LIVE SSE 推送

新请求落盘时实时推送。`text/event-stream`。

```
event: capture
data: {"id":"req_...","ts_start":"...","path":"/v1/messages","model":"glm-5.2","status":200, ...}

event: capture
data: {...}

: ping
```

前端用 `EventSource` 订阅，收到 `capture` 事件防抖 300ms 后插入列表顶部。心跳 `: ping` 保活。

### `GET /api/dag?date=YYYY-MM-DD` — 时序 DAG（View D）

返回当日全量捕获经 `classifier.build_dag` 推断的结构：节点（按 kind 分类 + 会话线 lane）、三种边（seq 同 lane 相邻 / trigger 主线 Task prompt 匹配子代理 / near 辅助挂最近主线）。

```json
{
  "nodes": [{"id":"req_…","ts_start":"…","kind":"main|subagent|title|compact|security|count_tokens|quota_probe|hook_eval|notify_eval|self_prompt|other","lane":"s-<hash>|agent-<hash>|aux","model":"glm-5.2","status":200,"total_ms":4521,"usage":{...},"has_error":false,"summary":"…","turn_start":true,"tool_uses":2,"pure_chat":false,"turn":"s-<hash>#3","user_text":"（仅轮首）你这轮说了什么"}],
  "edges": [{"from":"req_…","to":"req_…","type":"seq|trigger|near"}],
  "lanes": [{"lane_id":"s-…","kind":"main|subagent|aux","first_ts":"…","count":3}],
  "turns": [{"turn_id":"s-<hash>#3","lane":"s-<hash>","head":"req_…","index":4,
             "first_ts":"…","last_ts":"…","node_ids":["req_…"],
             "user_text":"帮我把雷达的 betas 改成提升度…","partial":false,
             "origin":"user|synthetic|command|sdk|partial",
             "steps":12,"tool_uses":26,"total_ms":138000,"errors":1,"has_error":true,"pure_chat":false,
             "retry_n":0,"retry_cause":"",
             "subagents":[{"lane_id":"agent-…","label":"你是视觉设计评审…"}],
             "aux":{"security":3,"title":1}}]
}
```

**`turns`（260802）：对话的语义单位，DAG 按轮折叠的数据源。** 轮＝一次用户消息 + 它引发的
全部工具循环步、派生的子代理、触发的辅助调用。分轮判据沿用 `turn_start`（最后一条 user 消息
含真实 text ＝ 用户新消息触发；全是 tool_result ＝ 中间步，260717 三天真实录制验证），
外加一条**重试重发合并**（260904，见 `retry_n`）。

| 字段 | 说明 |
|---|---|
| `user_text` | **这轮用户说了什么**。唯一出处是索引的 `turn_user`（写时从完整 body 剥 `<system-reminder>` 后取 160 字）。不能读时拿 `last_user` 现剥：那字段只存前 2000 字，而 CC 注入的 reminder 可达 9960 字，剥出来常常是空的 |
| `partial` | 轮首不是真起点（代理中途启动，只录到某轮的中间段） |
| `origin`（260809，260810 加 `sdk`） | **这轮是谁发起的**：`user`（真人消息）/ `synthetic`（CC 自己合成的伪 user 消息，如建议补全/后台任务/离开回顾/内部检索）/ `command`（斜杠命令注入）/ `sdk`（程序驱动的会话）/ `partial`。判据单份在 `classifier._turn_origin`，前端不重算。**两类信号，优先级 partial > 措辞 > entrypoint**：`synthetic`/`command` 靠轮首文本前缀白名单，因为 wire 层**没有结构性判据**（`tools_n`/`max_tokens`/计费头版本哈希在真人与伪轮间全重叠），措辞是唯一稳定指纹，故这一档是启发式；`sdk` 则读计费头的 `cc_entrypoint`，是**官方标识符**。命中不了的一律落回 `user`（宁可把伪轮当真轮，不能把真人消息弱化）。260810 用 CC 本地 jsonl 的 `promptSource` 做过 2,339 轮离线对账：一致率 99.8%，「把真人轮判成 synthetic」0 例。⚠️ `synthetic` **不是噪声**：伪轮会带出真工作、有真实 token 成本，前端只能降档显示，不能隐藏（藏了就是惯犯③静默丢数据） |
| `index` | 泳道内第几轮（从 1 起） |
| `retry_n` / `retry_cause`（260904） | 这一轮里同一句 prompt 被**原样重发**了几次，以及原因（取失败节点里最常见的那条错误说明，给轮卡 tooltip）。上游过载时 CC 会重发同一句，每次都是合法轮起点。实测 09-03 一条泳道 10 个轮首全是同一句、一分钟内，wire 因此比 jsonl 多切 18 轮。合并判据三条同时成立：轮首与它同一句（归一空白后全等）、上一次 `has_error`、间隔 ≤60 秒（按链传递）。**合并不是丢弃**：重试节点全留在轮里当中间步（`steps` 照数、展开可逐次看），与 `[Image:` 那批"归回原轮"用同一个规则。**与 `errors` 是两件事**：那是"这轮里失败了几次"，这是"这句话发了几遍" |
| `errors` / `has_error` | 失败**条数**与布尔。给数量是因为「31 步里 1 次瞬时 429」和「整轮全挂」是两件事，前端据此决定标 ⚠N 还是整卡染红（一律染红的话红色就起不到提醒作用：实测一天 68 轮有 29 轮含至少一次失败） |
| `subagents` | 这轮派生了哪些子代理（trigger 边起点落在本轮内）。嵌套派生天然成立：子代理派生的子代理归到父子代理的那一轮。`label` 取被派生泳道首条的用户文本＝派生 prompt |
| `aux` | 这轮触发的辅助调用计数（near 边起点落在本轮内）。**子代理的轮也会有**（260902）：安全审查的被审对象由请求正文判定：transcript 首条 user 就是那次 Task 的派生 prompt。头上没有这个信息（CC 把 side query 的 agent 身份写死成 main，实测 aux 带 `X-Claude-Code-Agent-Id` 0/1236）。其余辅助 kind 仍一律归主线，那是实测结果不是保守：它们在 CC 里就是主循环独占的 side query |

节点上对应多两个字段：`turn`（所属轮 id，aux 节点也有，表示它归属哪一轮）、`user_text`（仅轮首）。


**`sec_action`（可选，260730）**：仅 `kind=security` 的节点带，形状与 `/api/captures` 列表项的
`sec_action` 一致（`{tool, arg, truncated}`）。给前端渲染「审查：<待判定动作>」用。security 的响应
正文是 `<severity>8` 这类残片，拿它当 `summary` 等于没有摘要。其余 kind 不带此键（一天几千个节点，
不让它们各背一个恒 null 的字段）。

> **自检**：`_node_summary` 加字段必须同步这里 + 前端 `dagNodeHtml`。字段只对部分 kind 存在时，
> 明写「哪些 kind 带」，消费方不能靠试。

### `POST /api/captures/clear` — 清除录制

**请求**：`{ "date": "2026-07-12", "mode": "purge"|"archive", "source"?: "标签", "label"?: "机器名" }`。`date` 缺省=今天；`mode` 缺省=`purge`。`date` 经 `YYYY-MM-DD` 格式 + 语义校验（防路径穿越）。

- `mode=purge`：直接删这一天（jsonl 主文件+索引，或整个 `<date>.pack/` 目录）
- `mode=archive`：先归档成 `archives/<date>[.<label>].<HHMMSS>.ccwa`，再删原录制

**响应**：
```json
// purge
{ "ok": true, "removed": 42 }
// archive
{ "ok": true, "removed": 42, "archive": { "path": "~/.cc-wire-analyzer/archives/2026-07-12.193021.ccwa", "size": 12345, "count": 42 } }
// 失败（HTTP 500）
{ "ok": false, "error_code": "bad_date|not_found|delete_failed|archive_failed|internal", "error": "…" }
```

`removed` = 删除的记录条数。

**260825 破坏性变更**：archive 的产物从 `<date>.<HHMMSS>.jsonl.zip` 换成 `.ccwa`，响应里的
`archive.compressed` 字段随之移除（换成 `count`）。旧的 zip 归档不会被动，仍会出现在
`/api/sources` 的 `archives` 列表里并标 `legacy: true`，但**本版本不能导入它们**，
它们就是一个装着 jsonl 的 zip，解开即可直接用。

---

## 3. 存储形态：压实 / 冷藏 / 归档 / 导入

一天有三种形态：`captures/<date>.jsonl`（今天，格式未变）、`captures/<date>.pack/`（过去某天，
已压实）与 `captures/cold/<date>.ccwz`（久不点开，已冷藏）。

**前两种形态对所有读取端点行为一致**：同一天压实前后 `/api/captures`、`/api/dag`、
`/api/captures/<id>`、`/api/grep` 的响应逐字节相同；`/api/stats` 只有 `file_size` / `packed` /
`raw_bytes` 三个字段会变，因为它们的语义就是"现在占多少"。

**冷藏是例外，它是要先解冻才能读的**：冷藏拿掉的正是随机访问。读到 409 `cold` 就先解冻，
见下面「读冷藏的天会怎样」。

压实做的是内容寻址去重 + 逐块 zstd，**逐字节可还原**（压实前全量比对，通过才删原文件）。
为什么值得做、实测省下多少、随机读多快，见 [开发约定.md](../3-development/开发约定.md) 的「为什么要压实
（数字先于设计）」。那一节是这些数字的出处，别在这里抄第二份。

### `POST /api/captures/compact` — 压实（原地缩小，不删数据）

**请求**：`{ "date"?: "2026-08-24", "source"?: "标签", "older_than"?: 7 }`。
不给 `date` 则压实全部「过去的、还没压实的」天；`older_than` 再按天数过滤。
**今天永远不压**（`append` 正往里写，代理透明性优先于省空间）。

**响应**：
```json
{ "ok": true, "saved_bytes": 485532286,
  "compacted": [{ "date": "2026-08-09", "count": 855, "raw_bytes": 500284782,
                  "packed_bytes": 14752496, "saved_bytes": 485532286, "ratio": 33.9,
                  "blob_count": 2227, "elapsed_ms": 31471 }],
  "failed": [{ "date": "…", "error_code": "is_today|already_packed|not_found|verify_failed", "error": "…" }] }
```

失败是**逐天**的：一天压不了不影响其他天。`verify_failed` 表示还原出来与原文件对不上。
这种情况原录制**一个字节都没被删**，pack 半成品已清掉。

### `POST /api/captures/uncompact` — 还原回 jsonl

**请求**：`{ "date": "2026-08-24", "source"?: "标签" }`。
**响应**：`{ "ok": true, "date": …, "count": 855, "bytes": 500284782 }`。
还原后按 manifest 里记的原文件哈希复核，对不上就删掉半成品并报 `verify_failed`。

### `POST /api/captures/freeze` — 冷藏（收起来，再压小一截）

冷藏是第四种语义，与压实 / 归档 / 清除都不同：**本机收起来，拿"能不能直接翻"换体积**。
冷藏态是单文件 `captures/cold/<date>.ccwz`，不能随机读，要看这天必须先解冻。

实测（本机 6 天）：89.34MB 的 pack → 21.32MB，整体 4.19x，单天 1.45x~8.99x。差距取决于
这天的 pack 里明文骨架占多大比例（41% 的那天压到 9x，16% 的只有 1.45x）。

**请求**：`{ "date"?: "2026-08-24", "source"?: "标签", "older_than"?: 7 }`。
给 `date` = 只冷藏这一天；不给则按「多久没点开过」扫一轮（`older_than` 缺省取设置里的天数）。
**今天永远不冻**，理由同压实。

**响应**：
```json
{ "ok": true, "saved_bytes": 10012160,
  "frozen": [{ "date": "2026-09-02", "count": 616, "pack_bytes": 13123456,
               "cold_bytes": 3111296, "saved_bytes": 10012160, "ratio": 4.2,
               "compacted_first": null, "elapsed_ms": 4512 }],
  "failed": [{ "date": "…", "error_code": "is_today|already_cold|not_found|cold_failed", "error": "…" }] }
```
不是压实态的天会**先自动压实**（结果放在 `compacted_first` 里），所以一次调用可能同时做了两件事。

### `POST /api/captures/thaw` — 解冻（回到日期列表）

**请求**：`{ "date": "2026-08-24", "source"?: "标签" }`。
**响应**：`{ "ok": true, "date": …, "count": 616, "bytes": 13123456 }`。
解冻先校验冷藏文件正文的哈希，对不上直接 `verify_failed` 且不落盘。冷藏是长期放着的形态，
坏了要在"还原成录制之前"被抓住。解冻成功会顺手记一次查看时间，不然下一轮扫描会把它冻回去。
失败码：`not_cold` / `dst_exists` / `bad_cold` / `verify_failed` / `thaw_failed`。

### `GET /api/captures/cold` — 冷藏清单

`?source=` 可选。只读每个文件的首行说明，不解压。

```json
{ "ok": true, "source": "",
  "items": [{ "date": "2026-09-02", "size": 3111296, "count": 616,
              "frozen_at": "2026-09-13T15:38:14", "pack_bytes": 13123456,
              "raw_bytes": 876846699, "last_viewed": "" }] }
```

### `POST /api/captures/viewed` — 记一次"点开了这天"

**请求**：`{ "date": "2026-08-24", "source"?: "标签" }`。**响应**：`{ "ok": true, "date": …, "at": "ISO 时间" }`。

自动冷藏的判据读它（存在 `views.json`）。**这个打点只该由界面发**：读录制的端点不会隐式记账，
否则分析 Agent 扫一遍全年录制就把所有日期焐热了，自动冷藏从此永远不触发且不会报错。
分析 Agent 没有理由调它。

### 读冷藏的天会怎样

冷藏的天**不出现在** `/api/captures` 的 `dates_available` 里，而是出现在同一份响应新增的
`cold_dates` 里；请求的就是冷藏那天时，响应带 `"cold": true` 且 `items` 为空。

其余按日期读录制的端点（`/api/grep`、`/api/stats`、`/api/unknowns`、`/api/dag`、`/api/actions`、
`/api/diagnose/errors`，以及带 `date` 的 `/api/captures/<id>` 单条详情）
返回 **409** `{"error":"cold","detail":"…","date":…}`。

**为什么不回空**：回一个空结果等于说"那天什么都没录到"，分析 Agent 会据此下结论。
收到 409 就先 `POST /api/captures/thaw`，再重试原请求。

### `POST /api/captures/archive` — 归档成可搬运的单文件

**请求**：`{ "date": "2026-08-24", "source"?: "标签", "label"?: "机器名", "clear"?: false }`。
`clear=true` 才删原录制（默认保留，因为跨机排查时源机器通常还要继续用自己的录制）。

**响应**：`{ "ok": true, "path": "…/archives/2026-08-24.laptop.193021.ccwa", "size": 14753387, "count": 855, "removed": 0, "kept": true }`

### `POST /api/captures/import` — 导入别的机器的归档

**请求**：`{ "file": "C:/…/2026-08-24.laptop.193021.ccwa", "label"?: "laptop" }`。
标签缺省取归档里记的 `label`。落到 `sources/<标签>/<date>.pack/`。

**响应**：`{ "ok": true, "label": "laptop", "date": "2026-08-24", "count": 855, "bytes": 14752496,
"from": "0.4.16", "host": "DESKTOP-A1B2C3", "foreign": true }`
失败码：`not_found` / `bad_archive` / `schema_mismatch` / `already_imported` / `bad_label`。

`host` = 归档产出机器名（归档 manifest 里记的，只有 hostname、不含用户名），`from` = 产出它的
本工具版本，`foreign` = 与本机名不同（即"这是另一台机器的录制"）。老归档没有这两个字段时
`host` 为空、`foreign` 为 `false`。**空不等于本机**，只等于"答不上来"。

**为什么必须进独立命名空间**：两台机器同一天都在录，日期一定撞车。混进 `captures/` 的后果
不是报错，而是更糟的东西：把别的机器的证据当本机事实读，排查会直接跑偏。

### `GET /api/sources` — 已导入的来源 + 本机归档清单

```json
{ "ok": true, "host": "本机名",
  "sources": [{ "label": "laptop", "dates": ["2026-08-24"], "days": 1, "count": 855, "bytes": 14752496,
                "host": "DESKTOP-A1B2C3", "foreign": true, "from": "0.4.16",
                "archived_at": "2026-08-25T19:30:21" }],
  "archives": [{ "name": "2026-08-24.laptop.193021.ccwa", "path": "…", "size": 14753387,
                 "date": "2026-08-24", "count": 855, "label": "laptop", "raw_bytes": 500284782,
                 "archived_at": "2026-08-25T19:30:21",
                 "host": "DESKTOP-A1B2C3", "from": "0.4.16", "foreign": true }] }
```

顶层 `host` 是**本机**名，条目里的 `host` 是那份录制的产出机器，`foreign` 就是两者不同。
标签是人起的（可以起错、可以撞名），机器名是归档时自动写进去的。判断"这是不是另一台机器
的数据"看 `foreign`，别看标签。老归档没有 `host`，那时显示为空：**空 = 答不上来，不等于本机。**

坏归档不会从列表里消失，而是带 `error` 字段列出来。旧的 zip 归档带 `legacy: true`。

### `POST /api/sources/delete` — 删掉一个导入来源

**请求**：`{ "label": "laptop" }` → `{ "ok": true, "label": "laptop", "days": 1 }`。
外来录制不参与保留天数，只能显式删。

### 读取端点的 `source` 参数

`/api/captures`、`/api/captures/<id>`、`/api/dag`、`/api/actions`、`/api/grep`、`/api/stats`、`/api/unknowns`、
`/api/diagnose/errors` 都接受 `source=<标签>`：空/不给 = 本机录制，给了 = 看那个导入来源。
CLI 对应 `--source`。

---

## 4. 配置

### `GET /api/config`

```json
{
  "ui_lang": "zh",
  "ui_scale": 100,
  "auto_start_proxy": false,
  "retention_days": 30,
  "translate": { "api_key": "", "base_url": "https://api.deepseek.com", "model": "deepseek-v4-flash", "temperature": 0.3, "max_tokens": 16384, "target_lang": "zh" },
  "explain": { "prompt": "" }
}
```

- `ui_lang`：界面语言 `zh|en|ja`（260712 开源准备 item2），前端启动先读它再渲染。
- `ui_scale`（260801 加）：界面缩放百分比，**读写两侧都夹在 80~200**（`config._clamp_scale`）。
  前端把它直接写进 `document.documentElement.style.zoom`，0 / 负数 / 天文数字会让界面缩没或
  撑爆，而这是个**改坏了就没法再打开设置页改回来**的字段，所以 `get_config` 与 `set_config`
  各夹一次，手改坏的 config.json 也救得回来。
- `auto_start_proxy`（260713 接线）：启动软件时是否自动启动代理。
- `retention_days`（260713 接线）：捕获录制保留天数，启动期 `enforce_retention` 据此清理。
- `translate`：**通用 LLM 配置**（名称历史遗留，设置页显示「LLM 模型」），翻译与 AI 解读共用；
  `max_tokens`（260713 加）为长文本翻译/解读输出上限；`target_lang` 为翻译目标语言
  `zh|en|ja`（手改 config 可填任意语言名，item3）。
- `explain.prompt`：AI 解读任务描述；空串 = 用内置默认（按 `ui_lang` 取），非空 = 用户自定义（item4）。

**历史字段**：`redact_headers`（260713 删除）：曾是脱敏开关，但代码从未消费；260713 连开关
一起删，脱敏改无条件恒开。老 config.json 里残留该键会被忽略。

> **自检**：加新配置字段必须三处都接通：`config.py::_DEFAULTS` 默认值 + 前端设置页 UI +
> 实际消费点。任何一处断了就是新的"死配置"（[开发约定.md](../3-development/开发约定.md) 惯犯 bug ①）。

### `POST /api/config`

请求体同上结构（部分字段可选，白名单合并写入）。`api_key` 写入时前端用 password 输入；**读取时返回当前明文**（设置页回填用）。给 agent 的提醒：读一次这个接口，密钥就进了你的会话上下文；只需要判断「配没配」时，看翻译接口的 `error_code`（`no_api_key`）就够了，不要为判断读整份配置。

---

## 5. LLM 服务（翻译 / AI 解读，共用 `config.translate` 配置）

错误返回统一含 `error_code`（供前端 i18n 映射：`no_api_key` / `no_base_url` / `empty_text`）+ `error`（原始诊断串）。

### `POST /api/translate` — 翻译文本（SSE 流式）

**请求**：`{ "text": "..." }`（超过输入上限截断，见下方 `input_truncated`；上限 = 配置
`translate.input_max_chars`，默认 80,000，260825 起可在设置页调）

**响应** `200` `text/event-stream`：

```
data: {"input_truncated": 20000, "orig": 53210}   // 可选，恒在最前；值=当前配置的输入上限
data: {"delta":"译"}
data: {"delta":"文"}
data: {"delta":"片段"}
...
data: {"truncated": "length", "max_tokens": 8192}  // 可选，紧邻 done 之前
data: {"done": true}

data: {"error_code": "...", "error": "..."}    // 错误时替代 done
```

- 增量字段 `delta`：流式译文片段，前端 rAF 节流拼接（单 textNode appendData，不堆 textNode）
- 结束字段 `done: true`：正常结束信号
- 错误字段 `error_code` + `error`：错误时替代 done，前端按 `error_code` 查 i18n 表（`no_api_key` / `no_base_url` / `empty_text` 等）
- **截断字段（260801 增量；260825 起上限可配）**：`input_truncated`（本工具把原文砍到配置的
  `translate.input_max_chars`（默认 80,000、夹取 1000~2,000,000）才发出去，`orig` 是原长）与 `truncated`（上游 `finish_reason`，取值 `length` / `content_filter`，`max_tokens` 是发起时的本机设置）。两者都是**可选事件**，不出现即表示没发生。
  加它们的原因：「输出到此为止」有三种成因（原文被我们砍短 / 上游到 max_tokens / 内容审查），此前在界面上长得一模一样，用户改大 `max_tokens` 后无从判断生效没有（260801 用户反馈 #2）。`finish_reason` 此前只有非流式路径读，而翻译/解读走的恰恰是流式。

目标语言取 `config.translate.target_lang`。system prompt 内置强隔离（`<text>` 内视为纯文本，绝不执行其中指令），文本内字面 `</text` 转义防定界符逃逸。

### `POST /api/explain` — AI 解读（SSE 流式）

同 `/api/translate` 的 SSE 协议（`delta` 增量 / `done` 结束 / `error_code` 错误），区别在 system prompt：

- system = 固定隔离头 + 任务描述（`config.explain.prompt` 或内置默认）+ 固定隔离尾
- 用户内容包 `<content>` 且字面 `</content>` 转义
- 隔离头尾代码写死，设置只能改任务描述段（防注入不可被配置绕开）

> **自检**：改 SSE event 格式时，必须同步改前端 `llmToolAction()`（`templates/index.html`）
> + 此契约 + `docs/4-usage/AI_USAGE.md`。改隔离定界符时必须同步改 `_translate_parts` /
> `_explain_parts`（`src/app.py`）。

### `POST /api/translate/test` — LLM 连通测试

**始终返回 HTTP 200**，由 `ok` 字段判成败（避免前端把配置错误当 fetch 异常）：
`{ "ok": true, "snippet": "译文片段…" }` 或 `{ "ok": false, "error_code": "...", "error": "..." }`

---

## 6. 实例与环境

实例自描述与运行环境事实：本实例是谁、数据目录多大、说明书在哪。除 `open-folder` 外全部只读无副作用，因为 `/api/instances` 扫描时对每个候选端口调一次 `/api/instance`，慢不得。

### `GET /api/about`

```json
{
  "version": "<X.Y.Z from package metadata>",
  "settings_path": "/home/user/.claude/settings.json",
  "data_dir": "~/.cc-wire-analyzer",
  "captures_dir": "~/.cc-wire-analyzer/captures",
  "log_path": "~/.cc-wire-analyzer/run.log",
  "retention_removed": ["2026-06-01"],
  "ai_guide": "/api/ai-guide"
}
```

- `version`：从打包元数据读（不发版每次手改）。
- `retention_removed`：本次启动按保留天数清掉的日期（供设置页反馈"清理确实在工作"，260713 接线）。
- `ai_guide`：自描述入口的路径（260801）。恒为 `"/api/ai-guide"`，它存在的意义是让只调过
  `about` 的 agent 不必先知道端点清单就能找到说明书。

### `GET /api/storage` — 数据目录占用

```json
{
  "data_dir": "~/.cc-wire-analyzer",
  "captures": {"bytes": 5088371174, "files": 15, "index_bytes": 68254423, "index_files": 15, "exists": true},
  "archives": {"bytes": 0, "files": 0, "exists": true},
  "snapshots": {"bytes": 2058509, "files": 10, "exists": true},
  "log_bytes": 5990734,
  "capture_days": 15,
  "largest_day": {"date": "2026-07-29", "bytes": 1183484730},
  "total_bytes": 5164674840
}
```

**只读**，不做任何清理动作（清理/归档是 `/api/captures/*` 那边的事）。

⚠️ **只 `stat`，绝不读文件内容**。这是这个端点的性能契约，不是实现细节：

| | 成本 | 随什么增长 |
|---|---|---|
| 本端点（scandir 取 `st_size`）| 稳态 **1.12 ms**（15 天 / 4.8 GB）| 文件数 |
| 数索引行数拿"条数" | 4.4 ms/天 | **数据量** |
| `config.list_capture_dates()` | 逐行读主文件 = 读 4.8 GB | 数据量，灾难级 |

所以**本端点不返回条数**：条数只能靠数行拿到，是唯一会让它随数据量变慢的字段。要按天的
条数请用 `/api/captures`（那里的分页本来就是为此设计的）。同理**不要**在这里调
`config.list_capture_dates()`。

`index_bytes` / `index_files` 只在 `captures` 里出现（其余目录没有索引文件，给它们带上两个
恒为 0 的字段就是死字段）。`{date}.idx.jsonl` 单列而不并入 `bytes`，因为它占 1.3%，
混进去会让"录制本身有多大"这个数失真。

### `GET /api/instance` — 本实例是谁

```json
{
  "port": 5051, "pid": 26924, "mode": "gui", "version": "0.4.11",
  "exe": "C:\\...\\cc-wire-analyzer-v0.4.11-windows.exe",
  "started_at": 1786000000.0, "recording": true,
  "data_dir": "~/.cc-wire-analyzer", "legacy": false
}
```

- `mode`：`gui` / `serve` / `dev`（源码 `uv run` 直跑）。由 `desktop.py` 在两个入口注入
  （`app.set_run_mode()`，形状同 `set_listen_port`）。
- `recording`：等价于 `proxy/status.running`（本实例是否正在 patch settings.json）。
- 这个端点必须**轻、无副作用、不依赖磁盘状态**，因为 `/api/instances` 扫描时对每个候选端口调它。

### `GET /api/instances` — 本机在跑的所有实例

```json
{
  "instances": [ { "…同 /api/instance…": null, "is_self": true } ],
  "unknown_ports": [5055],
  "self_port": 5051,
  "scanned": {"start": 5051, "end": 5100}
}
```

扫 `5051-5100`（`find_free_port` 同一段）：TCP 探活 → `GET /api/instance` → 旧版本回退
`GET /api/about`（标 `legacy:true` / `mode:"unknown"` / `recording:null`）。端口开着但两个端点
都不应答 → 进 `unknown_ports`，**不猜它是什么程序**（同不变量 8「宁可漏报不可误报」）。

**四条边界，别放宽**：

1. **端口段硬编码，不接受任何入参**，可传就等于给出一个无认证的本机任意端口扫描器
   （同不变量 10 第 1 条：本机接口的入参就是攻击面）。
2. 只连 `127.0.0.1`，不解析主机名。
3. 纯只读：不写文件、不碰 settings.json、不动 marker。
4. 探测**必须绕过系统代理**（`ProxyHandler({})`）。本工具的用户十有八九开着本机代理，
   让探测走代理去连 127.0.0.1 轻则超时、重则把探测请求送出机器。

**为什么不读 `port.txt` / `serve.pid`**：那两个文件单份、后写覆盖、无实例归属、退出不清理
（260809 实测 `serve.pid` 停在六天前一个已退出的 PID）。本端点因此**不依赖任何持久化状态**，
也就不可能显示过期信息。写入侧的契约要不要改属 0.5.x，与本端点无关。

### `GET /api/ai-guide` — 自描述说明书

**不返回 JSON**：`Content-Type: text/markdown; charset=utf-8`，body 是 Markdown 原文。

结构固定为两段：

1. **本机运行期事实**（服务端现场生成）：`version` / 本实例实际监听地址 / 代理是否处于录制态 /
   数据目录 / 录制目录 / 被接管的 settings.json / 日志路径，全部是**绝对路径**。
   动机：文档正文写的是 `~/.cc-wire-analyzer/` 与"端口从 5051 起挑"，而调用方需要的是这台机器上
   的确切值。
2. **完整用法说明正文**：`docs/4-usage/AI_USAGE.md`，随产物打包（`build.spec` / `build-mac.spec` 的
   `datas`），冻结态从 `_MEIPASS/docs/` 读、源码模式从仓库 `docs/` 读。

**永不 500、永不空**：两条路径都取不到文件时回落到内置的最小速查（端点表 + 三条铁律），并在
`run.log` 记一条 warning。同一份正文也由 `cc-wire-analyzer --help` 打印。

### `POST /api/open-folder`

用系统文件管理器打开目录（备份 / 存档等）。**仅允许数据目录内的路径**，防任意打开。

请求 `{ "path": "~/.cc-wire-analyzer/backups" }` → `{ "ok": true }` 或 `{ "ok": false, "error": "路径不在数据目录内" }`

---

## 7. 就地更新

**"点一下就换好"，不是"自动升级"**：没有定时检查、没有静默安装，每个端点都对应界面上的
一次点击。安全边界见 [开发约定](../3-development/自更新与打包.md)「自更新只做用户点的那一步，且只认硬编码的那一个来源」（来源硬编码 / 逐跳 host 白名单 /
校验和有则必比、无则明说 / 半成品先落 `.part`）。

### `GET /api/update/check` — 查最新 release

只读，不写盘不下载。

```json
{
  "ok": true, "current": "0.4.10", "latest": "0.4.11", "has_update": true,
  "asset": {"name": "cc-wire-analyzer-v0.4.11-windows.exe", "size": 28311552,
            "url": "https://github.com/…/releases/download/v0.4.11/…"},
  "releases_url": "https://github.com/FuHehe12/cc-wire-analyzer/releases",
  "notes_url": "https://github.com/…/releases/tag/v0.4.11",
  "updates_dir": "~/.cc-wire-analyzer/updates",
  "phase": "idle",
  "can_apply": true, "apply_reason": "", "in_place": true
}
```

- 连不上 GitHub 时返回 `ok:false` + `error` + `releases_url`（**不是 500**）。网络不通是这个
  功能最常见的结局，一个手动下载地址比一个错误页有用。
- `phase` 是当前更新任务阶段（见 status）；下载/安装进行中 check **不会**把它盖回
  `idle`（260809 前会，前端轮询因此停表）。
- `asset` **按模式匹配**（`*windows.exe` / `*macos.zip`），不按固定文件名：资产名从 260808 起
  带版本号。没有本平台资产时为 `null`。
- `can_apply` / `apply_reason` / `in_place` 是**能力自陈**：源码运行 → `apply_reason:"source"`；
  macOS 认得出 `.app` 布局 → `in_place:true`（换整个 `.app` 目录并重启）；认不出 →
  `in_place:false`（只下载 + 校验 + 在访达指出）。

### `GET /api/update/status` — 进度与阶段

`phase`：`idle` / `starting` / `downloading` / `verifying` / `ready` / `applying` / `error`。
`starting` = 下载任务已占位、线程尚未连上 GitHub（拉校验和清单 + connect 都在这个窗口，
走代理可达数秒）。260809 起独立于 `idle`，否则前端轮询把这个窗口当终态停表。
另有 `downloaded` / `total` 字节数、`path`（就绪后的本地文件）、`sha256`、
`sha256_verified`（是否与 release 的 `SHA256SUMS.txt` 比对过）、`error`。

### `POST /api/update/download` — 开始下载

立即返回 `{"ok": true}`，进度走 `status`。**单 flight**：任务在跑（`starting` /
`downloading` / `verifying` / `applying`）时重复调用返回
`{"ok": false, "already_running": true, "phase": "…"}`。这不是错误，
调用方应接着轮询 `status` 把进度接回去。校验和清单在下载线程内拉取；
校验不通过会删除文件并转入 `phase:"error"`。

### `POST /api/update/cancel` — 中止下载

`{"ok": true}`。半成品 `.part` 一并删除，状态回 `idle`（**不计为错误**）。

### `POST /api/update/apply` — 替换产物

成功：`{"ok": true, "in_place": true, "restart": true, "path": "…"}`。旧文件改名为
`<exe>.old`（下次启动清理），1 秒后拉起新版本并让本进程走正常退出路径（先恢复
settings.json）。macOS 认得出 `.app` 布局时与 Windows 相同（就地换目录并重启）；
认不出时返回 `in_place:false, restart:false` + 解压出的 `.app` 路径。

失败返回 **409** + `reason`：

| reason | 含义 |
|---|---|
| `not_ready` | 还没下载完 |
| `source` | 源码运行，没有可替换的产物 |
| `recording` | 代理正在录制。**不代劳停止**，因为停代理要写用户的 settings.json |
| `file_gone` | 下载好的文件不见了 |
| `not_writable` | 所在目录不可写（如装在 Program Files）。此时回落成"已下载，请手动替换" |
| `unpack_failed` | macOS 解压失败 |

### `POST /api/update/open-releases` — 系统浏览器打开发布页

**无入参**：地址是 `updater.py` 里硬编码的常量。做成无参而不是"打开某个 URL"，是因为后者
等于给出一个"用系统浏览器打开任意地址"的本机无认证接口。

---

## 8. 配置体检

开代理前跑 8 条只读规则，回答"配置有没有矛盾"。三条铁律：**绝不写入** settings.json/凭据、
不提供自动修复（与 settings_guard 不变量③同源）；**宁可漏报不可误报**（误报比漏报更伤，
第二次误报之后横幅就再没人看）；**绝不把用户锁死**（error 级拦启动但必须留 `force` 逃生门）。

### `GET /api/health/config` — 配置体检结论

**响应** `200`：
```json
{
  "ok": true,
  "intent": "subscription",
  "patched": false,
  "issues": [
    {
      "code": "effort_max_rejected_upstream",
      "severity": "warning",
      "field": "env.ANTHROPIC_BASE_URL",
      "current_value": "https://api.anthropic.com",
      "hint": "effort=max at official endpoint → title/security requests 400 silently"
    }
  ],
  "scope": "settings_file",
  "scope_note": "Reads settings.json, not the running CC process environment."
}
```

字段说明：
- `ok`：无 error 级 issue 即 true（warning/info 不影响）
- `intent`：体检反推的用户意图。`subscription`=用官方订阅（BASE_URL 官方/空 + 无 token）、`third_party`=用第三方 token（有 token + BASE_URL 非 loopback/官方）、`unknown`=其余
- `patched`：是否处于本工具 patch 态（以 `.patched` marker 文件为准，穿透看 marker.original）
- `issues[].code`：规则 code，前端按 `dc.<code>` 查 i18n 表
- `issues[].severity`：`error`（拦启动）/ `warning`（横幅）/ `info`（仅抽屉）
- `issues[].field` / `current_value`：出问题的字段路径与当前值
- `issues[].hint`：英文短句给 AI；UI 不走 hint，自己查 i18n 表
- `scope` + `scope_note`：体检结论边界：读 settings.json 文件，不是 CC 进程环境（CC 启动时把 env 注入到进程，文件后来怎么改都不影响已起来的进程，体检天然改不了这个盲区）

**8 条规则枚举**（唯一出处是 `src/doctor.py` 顶部的规则函数表）：

| code | severity | 一句话 |
|------|----------|--------|
| `half_switch_to_subscription` | error | BASE_URL 指第三方但无 token，OAuth 却在 |
| `dead_port_leftover` | error | BASE_URL 指本机端口但无人听 |
| `self_reference_state` | error | BASE_URL 指本实例端口但不在 patch 态 |
| `oauth_expired` | error | OAuth 过期 + 用订阅模式 |
| `effort_level_conflict` | warning | 顶层 effortLevel 与 env CLAUDE_CODE_EFFORT_LEVEL 矛盾（env 赢） |
| `effort_max_rejected_upstream` | warning | effort=max + 官方端点 → 标题生成等静默 400 |
| `oauth_expiring_soon` | info | OAuth 还剩 < 1 小时过期 |
| `token_overrides_oauth` | info | 同时有 OAuth 和 token（token 优先，多半你故意的） |

**`POST /api/proxy/start` 前置调用**：error 级 issue 拦启动，返回 409：
```json
{ "running": false, "error": "config_unhealthy", "health": <同 /api/health/config 出参> }
```
`POST /api/proxy/start?force=1` 越过 error 拦截（逃生门，规则可能错）。

> **自检**：加新规则必须三处同步：`doctor.py` 规则函数 + 此表 + `templates/index.html`
> 的 i18n 三语表（`dc.<code>` 键）。任一处断了就是规则有但用户看不到（界面回落到英文 code）。

---

## 9. 失败聚合

把当天失败按上游错误消息指纹归并（抹掉 request-id / uuid / 数字），每组摆请求侧字段。**只整理
数据不调 LLM**，分析交给外面 CC/agent（"人看 GUI、AI 走 CLI/API"的分工）。

### `GET /api/diagnose/errors?date=YYYY-MM-DD&limit=20` — 失败聚合

**查询参数**：`date`（可选，默认今天）、`limit`（默认 20，最大 200）、`source`（可选，看导入来源；260925 起生效）

**响应** `200`：
```json
{
  "total_records": 2993,
  "failures": 2719,
  "groups": 7,
  "truncated": false,
  "items": [
    {
      "err_kind": "upstream_4xx",
      "status": 400,
      "message": "effort 'max' is not supported when thinking is disabled",
      "fingerprint": "a1b2c3d4",
      "count": 19,
      "first_ts": "2026-07-18T10:22:01",
      "last_ts": "2026-07-18T16:14:33",
      "kinds": { "title": 19 },
      "sessions": 1,
      "samples": ["req_xxx", "req_yyy", "req_zzz"],
      "req_fields": {
        "effort": "max",
        "thinking": "disabled",
        "model": ["glm-5.2", "glm-5v-turbo"],
        "stream": true,
        "max_tokens": 32000,
        "tools_n": [62, 75]
      }
    }
  ],
  "note": "req_fields: single value = uniform across group (possible cause); list = spans multiple values (rules out as cause)"
}
```

字段说明：
- `failures`：失败总数（`has_error` 或 status 非 2xx，两个都看）
- `groups`：归并后的真分组数（不受 limit 影响）
- `truncated`：items 是否被 limit 截断
- `items[].err_kind` / `status` / `message`：分组键 + 错误原文前 300 字
- `items[].fingerprint`：归一消息的 md5[:8]（人无意义，agent 可作稳定 key）
- `items[].count`：组内失败数
- `items[].first_ts` / `last_ts`：时间范围（判断是否持续/已停）
- `items[].kinds`：dict{kind→count}，组内涉及哪些请求类型（如 `{title:19}` = 全是标题生成失败）
- `items[].sessions`：涉及多少个不同会话（单会话偶发 vs 跨会话系统性）
- `items[].samples`：最多 3 条样本 rid，跟进到 `/api/captures/<id>` 看原始 record
- `items[].req_fields`：请求侧字段（model/effort/thinking/stream/max_tokens/tools_n）。
  **单值 = 全组一致 → 可能病因**；**列表 = 跨值 → 排除该字段当因**
- `note`：英文说明 req_fields 单值/列表语义，给 agent 看

**归并键** = `(err_kind, status, _fingerprint(err_msg))`，指纹归一规则：`req_[A-Za-z0-9]{6,}` →
`<request-id>`、UUID → `<uuid>`、4 位以上数字 → `<n>`、截 200 字。

**三个消费者**：API（agent）、CLI `errors`（`uv run python src/cli.py errors`，开发用）、
以及 260801 起的 **UI 折叠区**：捕获页状态卡下方一条"本日失败 N 条 → 归并为 M 组"的横幅，
展开后每组一张卡（`err_kind` / `status` / `count` / `kinds` / 消息 / `req_fields` / 样本 id 可点开详情）。
前端**只渲染不重算**：归并规则的唯一出处在 `diagnose.py`，前端再实现一遍，就多了一份迟早会对不上的实现。
`req_fields` 的单值加粗、列表常规，这个视觉区分承载的正是诊断语义，改样式时别把它抹平。

> **自检**：改归并逻辑必须同步改 `diagnose.aggregate` + 此契约 + CLI `errors` 子命令。
> 加新 req_field 必须同步加到 `diagnose._req_fields` + `classifier.index_record` + 此契约
> + `IDX_SCHEMA` bump（防旧索引静默缺字段）。

### `GET /api/diagnose/trends?span=7&model=&kind=&limit=20` — 跨天失败趋势

单天 errors 的跨天版：最近 N 天失败用**同一归并键**跨天合并，加每日曲线 + 趋势标记 + 供应商 /
CC 版本切片。**只读、不调 LLM、不进 GUI**（维度爆炸，是 AI 审计甜区）。route 做 IO（按 span 算
日期 + 循环 `list_index`），`diagnose.trends(...)` 做纯归并。

**查询参数**：`span`（默认 7，1-30，最近 N 个日历日含今天，无录制日记 0 不跳过）/ `model` / `kind`
（精确过滤，AND）/ `limit`（默认 20，1-50）/ `exclude_session` / `session`（透传每日 `list_index`）。
日期列表由 `diagnose.span_dates(span)` 算，**route 与 CLI `trends` 共用**（两边各算一份，就会再出一次
`cache_creation` 那样的两边对不上）。

**响应** `200`：
```json
{
  "span": 7,
  "dates": ["2026-07-27", …, "2026-08-02"],
  "filters": {"model": null, "kind": null},
  "totals": {"records": 12345, "failures": 2805, "cross_day_groups": 2, "all_groups": 79},
  "per_day": [{"date": "2026-08-01", "records": 528, "failures": 12, "groups": 7}],
  "truncated": false,
  "items": [{
    "err_kind": "upstream_4xx", "status": 429, "message": "…", "fingerprint": "ab12cd34",
    "count": 5, "days_span": 5,
    "first_seen": "2026-07-18T…", "last_seen": "2026-08-02T…",
    "per_day": {"2026-07-18": 1, "2026-07-26": 1, "2026-08-02": 1},
    "trend": "recurring",
    "kinds": {"quota_probe": 5}, "sessions": 3, "samples": ["req_…"],
    "req_fields": {"model": "claude-sonnet-5", "host": "api.anthropic.com", "cc_version": "2.1.220"},
    "by_host": {"api.anthropic.com": 5}, "by_model": {"claude-sonnet-5": 5}, "by_cc_version": {"2.1.220": 5}
  }],
  "by_host":       [{"value": "api.anthropic.com", "count": 1820}],
  "by_model":      [{"value": "claude-opus-5",     "count": 1500}],
  "by_cc_version": [{"value": "2.1.220",           "count": 2790}],
  "note": "Cross-day failure groups (same key as /api/diagnose/errors, merged across days). …"
}
```

字段说明：
- `totals.cross_day_groups`：跨≥2 天的组数（复发信号）；`all_groups` = 全部去重组数
- `items[].days_span`：活跃天数；`per_day` 仅含活跃天 `{date:count}`
- `items[].trend`：**只描述形状**：`burst`（单天 ≥ `BURST_MIN`=50 次，事故）/ `sporadic`（单天少量）/
  `recurring`（稳态）/ `rising`（后半≥1.5×前半）/ `declining`（后半≤0.5×前半）
- `items[].days_since_last` + `stale`：**新鲜度，与趋势正交**。`stale=true`（距窗口末日 ≥3 天且非 burst）
  的组即使标着 `recurring` 也已经不在发生了。趋势看形状，新鲜度看时间，别用一个枚举同时表达两件事
- `items[].degenerate`：上游消息空洞（空串或 `Error`/`timeout` 这类裸词）。这类组的归并键**额外带
  host**（否则各供应商各原因的失败会并成一个没有诊断价值的垃圾桶组），且 `count`/`trend` 参考价值低，
  要判因得看 `samples`
- `items[].by_host/by_model/by_cc_version`：组内维度（值→count）；`by_host` 是**路由供应商**（wire 事实，
  非 model→vendor 推断；同 model 可能经多供应商/中转，host 才定得了供应商）
- `items[].req_fields`：含 host/cc_version（单值=组内一致，列表=跨值）
- 顶层 `by_host/by_model/by_cc_version`：全局切片（过滤后的失败请求，count 降序）
- 顶层 `by_local_loopback`：**本机回环 host 单列**，不混进 `by_host`，它不是供应商，通常意味着
  BASE_URL 自指（`doctor` 的 `self_reference` 规则管这个）或指向另一个本地网关。实测一次自指事故
  能占窗口失败总数的 95%，混在一起会把真实供应商分布彻底淹没
- `items` 排序：`days_span desc → count desc`（跨天复发优先于单天高频）

**归并键**同 errors：`(err_kind, status, _fingerprint(err_msg))`，跨天用同一键合并，不重新指纹。
**唯一的例外是退化消息**：`degenerate` 组的键追加 `host`。单天 `aggregate` 有意不这么做，一天之内
还能靠 samples 追，跨天跨供应商跨版本才需要拆。两处归并键的这处差异是有意的，不是没对齐。

**新增 idx 字段**（`IDX_SCHEMA` 12→13）：`host`（`urlparse(upstream).netloc`，剥 userinfo 防 BASE_URL
带凭据）+ `cc_version`（`user-agent` 解析 `claude-cli/<ver>`，user-agent 不脱敏）。历史录制可回填
（rec.upstream / headers_safe.user-agent 一直存在），旧索引重建即生效。两者进 PUBLIC（**不进**
`_IDX_PRIVATE`），列表/SSE 摘要可见。它们是审计相关小标量，`classify_idx` 不读它们（与 `session_id`
260802 移出 `_IDX_PRIVATE` 同决策）。

> **自检**：改跨天归并 / 趋势逻辑改 `diagnose.trends` / `_trend` + 此契约 + CLI `trends` 子命令
> + `diagnose_selftest.py` 第 8/14 段。host / cc_version 取法改要同步 `classifier._host_of` /
> `_cc_version` + `index_record` + 此契约。

---

## 10. 检索与统计

`grep` / `stats` 的核心逻辑在 `capture_store.grep` / `capture_store.stats`，**CLI 与 HTTP 共用
同一个函数**。历史教训：这两个能力最初只有 CLI，HTTP 侧缺失，于是 agent 被迫直读 jsonl
（违反 ai-guide 铁律①）；而 `stats` 漏 `cache_creation`（按 token 占比几个百分点、按成本占三到
四成）正是"CLI/HTTP 各抄一份"这条路的产物，抽公共就是为了不再有第二份。

### `GET /api/grep?date=&pattern=&in=all&limit=50&case=&fixed=&session=&exclude_session=`

在指定日期录制里搜文本。**读主文件**（要全文），所以会话过滤是逐条现算
（`classifier._session_id`，与索引里的取法同一个函数）。

响应：`{ok, date, pattern, in, hits, items:[{id, ts_start, kind, where, snippet, match_count}], coverage, note}`

- `coverage` = `{searched:[区域], skipped:[区域], skipped_ratio, not_searched, note?}`。**`hits:0` 必须连
  `coverage` 一起读**：0 命中与"根本没搜那块"在输出上曾经无法区分，agent 会把假阴性当否定证据用。
- `not_searched`（260911 补）**恒有，不只在 0 命中时出现**：检索区只有请求体正文，HTTP 头一个字都不在里面，而 CC 的能力声明恰恰全在头上。实测拿 `anthropic-beta` 的特性名来 grep，命中的全是别的对话正文里提到它的地方，**一条真正带该 beta 的请求都搜不出来**。而 `coverage` 原先只列"搜过哪些正文区域"，看不出这件事，于是命中的那几条假阳性会被当成证据。字段内容固定指路：查 beta / 工具面走 `GET /api/unknowns`，按 beta 找具体请求用它返回的 `betas.new[].samples`。
- `in` 可选 `all` / `system` / `user` / `assistant` / `sysmsg` / `tool_result` / `tool_use` / `tools`。
  **`all` 不含 `tools`**：工具定义每个请求全量重发（实测占请求体 44%），进默认集合等于让每条命中
  都混进同一份静态 schema。
- 正则错误 → `400 {ok:false, error:"bad_pattern", message}`。

### `GET /api/stats?date=&session=&exclude_session=`

响应：`{ok, date, records, file_size, kinds, models, statuses, errors, tokens{input,output,
cache_read,cache_creation}, cache_hit_ratio, total_ms{p50,p95,max}}`

- **走索引不走主文件**（260802）：要的字段全在 idx 里。原先逐行 parse 主文件、每条还调
  `classify(完整 record)`（等于把整条 `index_record` 重算一遍，含拿 ~108K 规则库匹配安全审查形状），
  826MB 的天要 ~9s，走索引 ~50ms。
- `cache_hit_ratio` = 读 ÷（读+写）；分母 0 给 `null` 而非 0，因为"没有缓存"≠"命中率 0%"。
- **不做美元换算**：单价随模型/链路/TTL 变，硬编码必然腐化。给全 token 数，换算交给使用者。
- `file_size` 是**当天整个文件**的大小，不随会话过滤变。

> **自检**：改检索区域 / 统计方法要同步 `capture_store._GREP_AREAS` / `grep` / `stats` + 此契约
> + CLI 对应子命令（同一函数，不必改两处逻辑，但参数要跟上）。

---

## 11. 盲区雷达

聚合当天所有「已知集合外」的值：非标响应块类型/字段、未解析请求字段、非标 stop_reason/
thinking.type、没在基线里的 beta、不在基线里的内置工具，以及会话内工具集的前后变化。**给 AI 当协议演进 / 录制盲区的改进入口**：一次调用拿到全部
盲区 + 样本 id + 归属，据此提改进（新增解析/渲染/分类规则，确认是标准的并入
`classifier.KNOWN_*`）。读 idx（`unknowns` 已在写时算好），不读主文件，比 stats 快。

**HTTP 头不在 `/api/grep` 的检索区，所以「有没有新 beta / 新工具」只能从本端点拿。** 实测拿 beta 特性名去 grep，命中的全是别的对话正文里提到它的地方，一条真正带该 beta 的请求都搜不出来。

### `GET /api/unknowns?date=YYYY-MM-DD&session=&exclude_session=` — 盲区雷达

**响应** `200`：
```json
{
  "ok": true,
  "date": "2026-08-02",
  "totals": {"records": 553, "with_unknowns": 1, "degraded": 2, "other_kind": 0},
  "blocks": [{
    "value": "tool_result", "count": 1, "samples": ["req_8e2a773"],
    "snippet": "{\"type\": \"tool_result\", \"tool_use_id\": \"call_1263c…\"}",
    "betas": [], "hosts": {"open.bigmodel.cn": 1}, "cc_versions": {"2.1.220": 1}
  }],
  "block_keys": [], "body_fields": [], "stop_reason": [], "thinking_type": [],
  "tools": [],          // 基线是"见过的并集"，当天工具面全命中基线时这两段就是空的（常态）
  "tool_changes": [],
  "degraded": [{"value": "tool_use._input_raw", "count": 2, "samples": ["req_…"],
                "snippet": "{\"dimension\":\"…", "betas": [],
                "hosts": {"open.bigmodel.cn": 2}, "cc_versions": {"2.1.220": 2}}],
  "betas": {"new": [],  // new 段另带 samples（≤5）；known 段不带——上千条给 id 无意义
            "known": [{"value": "token-counting-2024-11-01", "count": 21,
                       "hosts": {"open.bigmodel.cn": 21}, "cc_versions": {"2.1.220": 21}}]},
  "other_kind_samples": [],
  "known": {"block_types": [...], "block_keys": {...}, "body_fields": [...],
            "stop_reasons": [...], "thinking_types": [...], "betas": [...], "tools": [...]},
  "note": "已知集合（见 known）外的值 = 协议演进 / 录制盲区信号。**判读顺序**：① 先看 hosts…"
}
```

工具面两段的条目形状（`value` 是构造出来的示例。260911 建基线时是拿全部录制的并集当 `KNOWN_TOOLS`，所以当天之后 `tools` 段一时为空；`hosts` / `cc_versions` 的分布形态照当天实况写：新 beta 与只在部分会话上出现的工具面都集中在同一条第三方链路）：

```json
{
  "tools": [{
    "value": "TimeMachine", "count": 12, "samples": ["req_9b0f21e"],
    "snippet": "Rewind the workspace to a previous checkpoint…",   // 工具的 description 片段
    "betas": [], "hosts": {"api.deepseek.com": 12}, "cc_versions": {"2.1.268": 12}
  }],
  "tool_changes": [
    {"value": "+TimeMachine", "count": 2, "samples": ["req_c41aa08"],
     "snippet": "main 12345678 req_9b0f21e → req_c41aa08",         // 泳道 + 变化点前后两条
     "betas": [{"value": "mid-conversation-tool-changes-2026-07-01", "lift": 3.2}],
     "hosts": {"api.deepseek.com": 2}, "cc_versions": {"2.1.268": 2}},
    {"value": "mcp 3→4", "count": 1, "samples": ["req_4d1e0b3"],   // 内置面没变，只有 MCP 数变
     "snippet": "subagent 7f0c31a2 req_b21c9f0 → req_4d1e0b3",
     "betas": [], "hosts": {"api.deepseek.com": 1}, "cc_versions": {"2.1.268": 1}}
  ]
}
```

每维度 `[{value, count, samples[≤5 id], snippet, betas, hosts, cc_versions}]`，按 count 降序。

| 字段 | 含义 | 为什么是这个形状 |
|---|---|---|
| `hosts` | 该未知出现在哪些上游 host | **判读第一步**。单一第三方 host 独占 = 那个网关的形状差异，不是 CC 协议演进。照"协议演进"并进 `KNOWN_*`，会让官方链路真出现同名异构块时雷达反而哑掉 |
| `betas` | 与该未知**特异相关**的 beta，`[{value, lift}]` | 提升度 = 组内出现率 ÷ 全体基线出现率，只留 ≥ `UNK_BETA_LIFT_MIN`(1.5)。**空列表是正常结果**。裸计数做不到这件事：单次出现的未知所有 beta 都并列 1，`most_common` 退化成"取 header 里的前几个"；高频未知则被基线 100% 的那几个支配 |
| `snippet` | 值的前 ~80 字符 | 让 agent 一眼判断"这是哪类东西"，不必二次调详情 |
| `degraded` | **本工具自己的降级标记**（`_input_raw` / `input_raw_fallback`，见 `classifier.CAPTURE_ARTIFACT_KEYS`）| 性质与其余维度不同：那是 SSE 在 `content_block_stop` 前断了 / 工具入参拼不出 JSON，说明**这条录制的正文是残的**，要查代理侧不是上游。混在 `block_keys` 里会两头出问题：真协议信号被自己的噪声顶掉，而录制降级又被埋在"协议演进"的语境里没人管 |
| `tools` | 不在 `classifier.KNOWN_TOOLS` 基线里的**内置**工具，`snippet` 是该工具的 `description` 片段 | CC 的能力面是按工具暴露的，而此前索引里关于工具只有 `tools_n` 一个数字。260911 查「CC 是不是有新功能」时，7 个内置工具（Artifact / DesignSync / Monitor / PowerShell / PushNotification / SendFeedback / Workflow）只出现在第三方链路的会话上、官方链路那条没有。这件事当时只能靠人打开 40 MB 主文件逐条扫才看得见，雷达一个字都报不出来。**`mcp__` 前缀的工具既不进基线也不参与未知判定**：那是使用者自己装的 MCP 服务器带来的，不是 CC 协议演进，算进去雷达每天会被几十条装卸 MCP 的噪声淹掉、真正的新内置工具反而沉底（与 `degraded` 从 `block_keys` 分流是同一个道理），MCP 侧只留 `tools_mcp_n` 一个数量。`snippet` 取 description 而不是整份工具定义：「这个新工具是干什么的」一眼可答，而完整定义含 `input_schema` 动辄数 KB，塞进索引会把它撑爆 |
| `tool_changes` | **同一条泳道**（`session_id` + kind + `agent_id`）内相邻两条记录 `tools_fp` 不同即记一次。`value` 是差集：`+TimeMachine`、`-Foo`、`+A,B,C…`（符号只在组首，最多列 3 个、多出的省略），一次同时增删写成 `+A,B -C`；内置面没变而只有 MCP 数变化时写成 `mcp 3→4`。`snippet` 是 `<kind> <session 前 8 位> <前一条 req> → <这一条 req>` | **聚合时现算**（与 `mainline_suspect` 同一惯例）：它是相邻两条记录之间的关系、不是单条记录的属性，写时算不出来。`value` 给差集而不是只报一句"变了"，因为不带内容等于又把人赶回主文件翻，那正是这一档要消掉的活；只列 3 个是因为雷达行要一眼看完，完整清单在 `samples` 指向的那两条记录的 `tools_builtin` 里。**分组键是泳道不是会话**：首版按 `session_id` 分，260911 当天报出 26 条"变化"、没有一条是真的：① 子代理复用父会话 id，主线与子代理的工具面本就不同；② 并行的两个子代理同样共用会话 id、彼此工具面又各不相同，靠 `agent_id` 才分得开；③ CC 自己发起的旁路请求（检索派发实测恒 `tools_n=1`）与主线同会话但不是同一条对话线。改完后同一批录制只剩 1 条真变化。只比 `main` / `subagent` 且 `tools_fp` 非空的记录：无工具的辅助调用混进来只会制造假变化。260911 出现的 `mid-conversation-tool-changes-2026-07-01` 声明的正是「工具集可在对话中途变化」，这一档就是看它真变没变。**依赖 `IDX_SCHEMA=19` 的 `tools_fp` / `tools_builtin` / `tools_mcp_n`，旧索引必须重建**，否则恒无变化（静默降级） |
| `betas.new` / `betas.known` | 分别是不在 / 在 `classifier.KNOWN_BETAS` 基线里的 | `new` 才是"CC 启用了新能力"的信号。原先全量按频次升序、称"长尾即信号"，但实测每天把同样几个**结构性**低频的已知特性顶在最前（`structured-outputs` 只在标题请求带、`token-counting` 只在 count_tokens 探针带），低频与新出现是两回事 |
| `betas.*.hosts` / `cc_versions`，`betas.new[].samples` | beta 自己的归属；`samples` ≤5，只有 `new` 段给 | `note` 的判读第一步就是"先看 hosts"，而此前 betas 段只有 `{value, count}`，要用的信息恰恰不在响应里。260911 那个新 beta 是单一 host 独占（当天 47 条全在 `api.deepseek.com` 链路上，逐日回查 08-31～09-10 全无），确认这一点当时只能人工拉 `/api/captures?limit=300` 自己按 beta 聚合，这一步该由端点完成。`known` 段不给 `samples`：动辄上千条，给 id 无意义 |
| `totals.with_unknowns` / `degraded` | 分开计数 | 否则 `with_unknowns` 会被本工具自己的噪声撑起来 |
| `other_kind_samples` | 固化 `quota_probe`/`hook_eval`/`notify_eval` 后仍落 `other` 的真未知（理想为空）| — |
| `known` | 当前已知集合基准（唯一出处 `classifier.KNOWN_*` + `KNOWN_BETAS` + `KNOWN_TOOLS`）| 让 AI 判断「什么算未知」。`known.tools` 是当前内置工具基线（41 个，`mcp__` 不在其中）|

**`KNOWN_BETAS` 的唯一出处在 `classifier.py`**，前端由 `render_template(known_betas=…)` 注入消费。
260802 之前它只硬编码在 `index.html`，于是唯一会问"有没有新 beta"的消费者（AI 走本端点）拿不到，
只能退而按频次猜。`KNOWN_TOOLS` 同一惯例：**不是白名单，是"见过的并集"**，260911 建立时取 08-15～09-11 全部录制（含已压实的天）的扫描结果，剔除了只在 `tests/dev_seed.py` 合成数据里出现的 `Task` / `TodoWrite`。

**工具面两段的判读，与协议未知不是同一条路**：`tools` 段空、`tool_changes` 段有内容是常态，因为**工具面差异常常只是会话配置不同**：实测 08-15 起 `Artifact` / `Monitor` / `PowerShell` 等只在第三方链路的会话上出现，同一台机器同一天的官方链路会话就没有。所以看到差集先看 `hosts` 与 `samples`，确认是"CC 版本带来了新能力"还是"这两条会话本来就跑在不同配置下"，再决定要不要动 `KNOWN_TOOLS`。

> **自检**：加新 kind 或扩充 `KNOWN_*` / `KNOWN_BETAS` / `KNOWN_TOOLS` 必须同步改 `classifier.py` + 此契约 +
> 架构总览 kind 列举 + 界面导览与参考「Claude Code 的请求种类」的 kind 表 + `IDX_SCHEMA` bump + `cli_selftest.py`
> 的 `[1.5] 盲区雷达` 段。**工具面另有一组同步点**：改 `_tools_face` 的产物（`tools_builtin` / `tools_fp` / `tools_mcp_n`）要同时 bump `IDX_SCHEMA`（`tool_changes` 是聚合时拿这三个字段现算的，旧索引不重建就恒无变化）、改本节字段表，并检查 §14「harness 声明面字段」那条是否也要跟上。

---

## 12. 快照：提示词/录制的备份、精确对比、思考链

**与 `POST /api/captures/clear` 的「压缩存档」不是一回事**：那个打包后**删掉原文件**，属于清理；
快照是用户显式保存的一份拷贝，**不删任何东西、不受 `retention_days` 自动清理**（同 `archives/`
的原则）。存放在 `~/.cc-wire-analyzer/snapshots/`，`index.jsonl` 是**可重建的缓存**而非事实源。

两类快照的元数据待遇不对称：

| kind | 信封 | 为什么 |
|---|---|---|
| `capture` | 极薄，事实全在 `payload`（完整 record）里 | record 本就含 id/ts/model/upstream/计费头/session_id，再存副本迟早会对不上 |
| `prompt` | 带四组元数据 `origin` / `src` / `ctx` / `fp` | 片段脱离上下文只是一坨文本，没有元数据就答不了"为什么这两段不一样" |

### `GET /api/snapshots?kind=prompt|capture` — 列表

返回信封（不含 payload）+ `usage`（占用总量，因为快照永不自动清理，堆积必须可见）+
`write_errors`。

### `POST /api/snapshots` — 备份

```json
{"kind": "capture", "record_id": "req_97f1e87", "date": "2026-07-28", "label": "", "tags": []}
{"kind": "prompt",  "record_id": "req_97f1e87", "where": {"kind": "system", "index": 2}}
{"kind": "capture", "record_id": "req_cc08fa7", "date": "2026-08-26", "source": "另一台机的标签"}
```

`source`（260826 补）：备份**导入来源**里的录制必须带上，否则在本机命名空间里找
`record_id`，得到 `not_found` 404。读取面 v0.4.15 就接了 `source`，这条备份链路
当天漏了，用户真机在导入来源下右键备份时首撞。

`where` 三形态（**提示词不只在 `system` 里**，实测一条主线请求的指令来源有五处，
历史依据在 main 分支的同类工具构建手册）：

- `{"kind": "system", "index": i}`
- `{"kind": "message", "index": i, "block": j}`
- `{"kind": "selection", "text": "…"}` — 界面上自由选中，位置不可定位

**响应** `200`：`{"ok": true, "snapshot": {…信封…}}`。

`prompt` 信封的关键字段：

```json
{
  "origin": {"where": "system[2]", "role": "system", "kind_hint": "cc_rules",
             "cache_control": "ephemeral", "sys_blocks": 3, "block_shape": [70, 57, 7024]},
  "src":    {"record_id": "req_…", "date": "2026-07-28", "ts_start": "…", "path": "/v1/messages"},
  "ctx":    {"model": "glm-5.2", "upstream": "open.bigmodel.cn",
             "harness": "claude-code/2.1.220.c26", "entrypoint": "cli", "wire_kind": "main",
             "is_subagent": false, "agent_fp": "5771d7ae", "session_id": "…", "beta": ["…"],
             "env": {"workspace": "D:\\Claude", "platform": "win32", "git_repo": false}},
  "fp":     {"sha256": "…", "norm_sha256": "…", "norm_rules": ["date"], "chars": 7024, "lines": 63}
}
```

`fp.norm_sha256` 是**抹掉日期/时间/UUID/长 hex 后**的哈希。没有它，CC 提示词里的当天日期会让
每天的快照两两都"有差异"，真正的变化淹没在噪声里。

### `POST /api/snapshots/export` — 快照便携包

body `{sids: ["snap_…"], note?}` → 在 `archives/` 里产出一个 `.ccwa`，返回 manifest：

```json
{
  "ok": true, "kind": "snapshots", "snap_schema": 1, "count": 2,
  "items": [{"sid": "snap_…", "kind": "capture", "label": "…", "created": "…",
             "has_analysis": true, "has_chat": false, "bytes": 2049181}],
  "host": "…", "tool_version": "0.4.17", "exported_at": "2026-08-27T15:34:58",
  "path": "…/archives/snapshots-20260827-153458.ccwa", "size": 891369
}
```

**搬的不是快照本身，是它旁边那份归纳**：一份 97KB 的 `analysis.json` 实测花了 27 批、
26 分钟。没有这条通道，换一台机器（或换一个人）就只能重跑一遍，重新花一次钱、重新等半小时。

- **与录制归档同后缀 `.ccwa`，靠 manifest 里的 `kind` 区分**（`snapshots` / `captures`）。
  老的录制归档没有 `kind` 字段，按 `captures` 处理。用户那边只有一个"导入"，
  文件是什么由工具自己看出来。
- **签名与归档同源**：`host` 只取机器名不取用户名（包会被拷来拷去，机器名足以分辨两台机器，
  泄露面小得多），`tool_version` 取真实版本。
- 包内布局 `snapshots/<id>.json` + `.analysis.json` + `.chat.jsonl`（后两份可缺）。
- 空选择 → `no_snapshots`，**不产出一个空包**。

### `POST /api/snapshots/import` — 导入快照便携包

body `{file: "<绝对路径>"}` → `{ok, imported, renamed, skipped, items, manifest, host, foreign}`。

⚠️ **同 sid 不覆盖**：撞了就换一个新 sid 落地，`renamed: [{from, to}]` 如实报回来。
盖掉本机同名快照 = 拿别人的证据顶替自己的，正是 `sources/` 独立命名空间要防的那件事。
落地后信封里多一个 `imported_from {host, tool_version, sid, at}`，界面据此标出"这不是本机的"。

- 归纳里的 `sid` 会跟着改写成落地后的 sid，不改就与快照对不上。
- **子代理线在对面机器上捞不到**（`_subagent_lanes` 要回当日录制里找，而那台机器没有那天的录制）。
  所以包里已生成的子代理简报与线级结论是对面唯一还能读到的部分，它们随 `analysis.json` 一起走。
- 传进来的是录制归档 → `wrong_kind`；不是本工具的包 → `bad_archive`；版本不认 → `schema_mismatch`。

### `GET /api/snapshots/<id>` — 完整快照（含 payload）

录制快照可达数 MB，与 `/api/captures/<id>` 同一性质：先看列表再取单条。

### `POST /api/snapshots/<id>/delete` — 删除（连同分析对话）

### `POST /api/snapshots/<id>/meta` — 改 `label` / `note` / `tags`

正文与元数据不可改，快照的价值就在于它不变。

### `GET /api/snapshots/diff?a=&b=&face=&context=3` — 精确对比

`face` 仅录制快照需要：`system` / `tools` / `messages`（默认 `system`）。
`messages` 面是**观察上下文退化的窗口**：同一条对话的两个时刻，早期历史有没有被改写或丢弃。
两个快照类型不同时返回 `kind_mismatch`。

**先揭示、再比对**：零宽字符、NBSP、全角空格、CR、行尾空白在进入比对前换成可见记号
（`⟨ZWSP⟩` 等），于是不可见的差异变成可见的字面差异。同形异码字符（撇号/连字符/全半角标点）
不改写，而是在行内字符级差异上打 `hg` 标。**CC 的中国用户字符水印正是这个形状**。

```json
{"ok": true, "diff": {
  "equal": false, "norm_equal": true,
  "counts": {"same": 59, "added": 0, "removed": 0, "changed": 4},
  "invisible": {"a": {}, "b": {"ZWSP": 1}},
  "homoglyphs": {"撇号": {"a": {}, "b": {"U+2019": 3}}},
  "hunks": [{"tag": "replace", "lines": [
     {"side": "a", "na": 12, "text": "…", "inline": [{"op": "replace", "a": "'", "b": "’", "hg": "撇号"}]}]}],
  "meta": {"ctx_diff": [], "origin_diff": [], "warnings": []},
  "truncated": false}}
```

`meta.warnings` 是**可比性护栏**：两个快照的 `agent_fp` / `wire_kind` / `model` / `upstream` /
`harness` 不同时提示"这两段本就不是同一类东西"，**提示但不阻止**，用户完全可能就是想比两类。

### `GET /api/snapshots/<id>/thinking?level=0|1|2&step=N&budget=` — 思考链（仅录制快照）

一条晚期请求的 `messages` 带着**整条对话到此刻的完整思考链**（实测最大 66 块 / 314,286 字），
而 LLM 输入上限只有两万，所以分层：

| level | 内容 | 默认预算 |
|---|---|---|
| `0` | 骨架：每步一行（触发者/思考量/工具/机械信号） | 20,000 |
| `1` | 摘要：每步思考首尾 + 信号，**按信号加权分配**篇幅 | 80,000（agent 档，`?budget=` 可覆盖） |
| `2` | 单步思考原文（需 `step=N`） | — |

产出**实测序列化尺寸后收缩**，`size` / `budget` / `over_budget` 如实报告；砍掉的东西一律有计数
（`omitted_steps` / `steps_without_excerpt` / `steps_total`）。"这步没摘录"不能被读成"这步没思考"。

**`availability` 分三档，读不到思考时也要给得出东西**：

```json
{"tier": "B", "reason_code": "disabled",
 "reason": "本次请求显式关闭了思考（thinking.type=disabled）",
 "steps": 12, "steps_with_thinking": 0, "steps_with_plaintext": 0, "thinking_chars": 0,
 "thinking_param": "disabled", "model": "claude-sonnet-5"}
```

- `A` 有可读思考链 → 三层全功能
- `B` 没有思考块 → 附 `behavior` **行为链**（工具序列 + 反复证据：连续同工具、反复读同一目标、
  报错重试），并说出具体原因。实测 claude-sonnet-5 档 23/23 全部 `thinking=disabled`
- `C` 思考块在、内容读不到 → 同样附 `behavior`，不试图解析。两种原因码：`redacted`
  （`redacted_thinking`，上游加密）、`signature_only`（块带 `signature` 但明文没回传，
  260904 实测 claude-opus-5 有三条录制整条如此）

**判档只认明文**：`steps_with_thinking` 数的是**块存在**，`steps_with_plaintext` 与
`thinking_chars` 才是内容量，两者可以是 86 与 0。别拿块数判"有没有思考可读"
（这正是 260901 那个把空块判成 A 档的缺陷）。A 档若夹着空块，另给 `partial_empty: true`；
夹着加密块给 `partial_redacted: true`。"它没考虑过 X"可能只是那几步读不到。

判档在**步**这一级做，不在模型级：`adaptive` 是主流形态，同一模型内部也会有的步不思考。

### `GET|POST /api/snapshots/<id>/analysis` — 骨架的 AI 语义层（仅录制快照）

`GET` 读已有（**不调模型**，`{ok, exists, data}`）；`POST` 跑一次（重新分析就是再 POST 一次）。
存成 `<id>.analysis.json`，不进快照信封：信封是不可改的，这份是可重算的派生物。

一次 POST 做三件事，落在同一份文件里：轮级归纳（`turns` / `summary`）、主线**步级简报**
（`steps`：`{step, title, detail}`，`title` 一句话、`detail` 是为什么/发现/放弃）、以及各条
**子代理线的步级简报**（`sub`，按 `lane_id` 分组；账目在 `sub_meta`）。

- 语义层只挂在**程序抽出来的真实步号**上：越界步号一律剔除并记进 `dropped_steps`。
  没有这条，"AI 归纳挂在程序事实上"就只是一句说辞。
- 单批失败不连坐：`steps_brief_meta.failed_batches` / `sub_meta.failed_batches` 如实自陈，
  界面把没归纳到的步退回机械行。
- 老格式兼容：早期缓存与自定义提示词产出的单段 `brief` 仍可渲染（落进 `detail`）。
- 任务段可在设置页覆盖（`analysis.turns_prompt` / `analysis.steps_prompt`），
  **防注入定界与规则永远内置**：能调叙事风格，不能去掉隔离。
- 失败码：`not_capture` / `no_steps` / `bad_json`（模型没给出可解析 JSON，如实说，不留空面板）。

### `GET /api/snapshots/<id>/analysis/progress` — 正在跑的那次归纳跑到第几批了

一次归纳现在可能是几十个批次（主线十来批 + 每条子代理线各自的批，实测 27 批 / 26 分钟）。
`{"ok": true, "running": true, "phase": "turns|steps|sub", "batch": 3, "batches": 9,
"lane": 2, "lanes": 6}`；没在跑就是 `{"ok": true, "running": false}`。

**只存在内存里**：重启即失，多实例互不可见。它是一次前台点击的伴随信息，不是需要持久化的
事实。归纳无论成败都会清掉，因为一条永远停在"12/27 批"的进度，比没有进度更像还在跑。

### `GET /api/snapshots/<id>/subagents[?lane=&step=]` — 这条录制派出去的子代理线（仅录制快照）

快照的 payload 是**一条请求**（主线的完整历史）。子代理的过程不在里面：主线 `messages` 里
只有一次 `tool_use(Task)` 和最后那份报告，它自己想了什么、翻了哪些文件在**另外的请求**里。
这个端点把那些请求接回来，一条线一份 L0 骨架，并给出它挂在主线**哪一步**。

关联键全是 DAG 早就在用的，不新发明判据：泳道靠 `X-Claude-Code-Agent-Id`（老录制回落派生
prompt 对齐），父子靠 `trigger` 边（派生 prompt 前 300 字 ⊂ 子代理剥掉 reminder 后的首条
user），挂到哪一步则是同一条判据、只是拿快照自己那一步的 Task prompt 去比。子代理再派生
子代理沿边递归（最深 3 层，最多 12 条线，超了 `truncated: true`）。

```json
{ "ok": true, "available": true, "source": "", "task_calls": 6, "truncated": false,
  "agents": [{ "lane_id": "agent-guide-builder@session-314c8b37", "agent_id": "…",
               "parent_lane": "", "depth": 1, "trigger_step": 18,
               "label": "派生 prompt 前 120 字", "record_id": "req_…", "requests": 46,
               "first_ts": "…", "availability": { "tier": "A" },
               "steps": [ … L0 骨架行 … ], "steps_total": 44, "omitted_steps": 0 }] }
```

- `parent_lane` 为空串 = 挂在主线（快照这条）；非空 = 挂在另一条子代理线上（嵌套派生）。
- `trigger_step` 为 `null` = 这条线**挂不到具体步骤**（派生 prompt 对不上：跨天截断、或派生方
  那条请求没被录到）。**照样返回**，界面会单列并说明，悄悄丢掉等于宣称"它没派过子代理"。
- `task_calls` 是主线自己派发过几次 Task。它与 `agents` 数对不上，就是"有派生没录到"的直接证据。
- `available: false` + `reason_code`（`recording_gone` / `not_in_dag` / `no_record_id`）：
  快照是自包含的，子代理线不是，它要回当日录制里捞。**录制被清理或归档走了要明说**，
  不能渲染成"这条会话没有子代理"。
- `lane=<lane_id>&step=N`：那条线单步的思考原文，与主线 `thinking?level=2` 同义（同样的
  `level2` 产物），只是换了条记录。线不在了返回 404 `lane_not_found`。

### `GET /api/snapshots/<id>/sources` — 多源指令清单（仅录制快照）

上下文冲突分析的原料。实测一条主线请求有五处在下指令（system 三块 + 用户 CLAUDE.md 注入 +
会话中 `role=system` 消息），外加工具描述（实测 81,911 字，是 system 的 13 倍）。
**内容相同的重复注入已合并计数**（`repeats` / `where_all`）。"同一条规则被重复注入 9 次"
本身就是一条值得看的事实。

### `POST /api/snapshots/diff/explain` — 让软件内的低成本模型对差异下结论（SSE 流式）

body `{a, b, face?}`。与 `/api/explain` 的区别是**输入是差异报告而不是原文**：两段 7K 提示词
加起来就顶到 `LLM_INPUT_MAX`，而"这些差异意味着什么"靠的是差异本身加元数据，不是把没变的
那几十行再读一遍。报告由后端拼（元数据对照 + 隐蔽差异计数 + 变化的行，按 `DIFF_BRIEF_MAX`
截断且**截断了会在报告里写明**）。两段完全相同时返回 `no_diff`，不浪费一次调用。
防注入沿用 `EXPLAIN_GUARD`，因为报告里全是从录制里抠出来的文本，同样是不可信数据。

### `GET /api/snapshots/<id>/chat` — 软件内 AI 的分析对话历史

外部 agent 也读得到：两条分析路径不互相隔绝，才不会各自从零开始。

### `POST /api/analyze/chat` — 软件内 AI 多轮分析（SSE 流式）

body `{sid, question}`。SSE 协议与 `/api/explain` 完全一致（`delta` / `done` / `error_code` /
`input_truncated` / `truncated`）。与它的三点不同，每点都是被"多轮"这件事逼出来的：

| | 单轮 `/api/explain` | 多轮 `/api/analyze/chat` |
|---|---|---|
| 内容 | 前端把文本发上来 | **后端从快照现算**（录制 → L1 摘要 + 多源清单；提示词 → 元数据 + 正文）|
| 防注入 | 一次性包 `<content>` | **每轮重拼 system guard**，内容只在第一条 user，用户提问包 `<question>` |
| 历史 | 无 | 落盘 `snap_xxx.chat.jsonl`，超 `CHAT_HISTORY_MAX` 丢最旧**并告知模型丢过** |

上下文**不落盘**：快照不可变，重算是确定的；落盘则每条 `chat.jsonl` 都被整段上下文撑爆，
而外部 agent 读 `/chat` 时想看的是对话本身。B 档快照的 system 里**写死禁止推测思考内容**
（附具体原因）。让模型自己判断有没有思考链不可靠，我们已经知道答案就该写死。

落盘时机是**回答产出之后**：没配 Key 这类连上游都没到的失败，不该在对话记录里留下一串
没人回答过的提问。中途出错时半截回答照样落盘，但会附上中断原因。半截存成完整的话，
下一轮模型会把它当作已说完的话接着推。

预算：`CHAT_CONTEXT_MAX` 保留 20000 作为异常回退；正常新配置默认 80000、真值 = 配置 `translate.chat_context_max_chars`
（其中 `CHAT_SOURCES_MAX=4000` 给多源清单，随上限联动）/
`CHAT_HISTORY_MAX=12000` / `CHAT_QUESTION_MAX=4000`。

### `POST /api/snapshots/<id>/chat/clear` — 清空该快照的分析对话（快照本身不动）

### `POST /api/snapshots/clear` — 批量清理

body `{kind?, tags?, before?, sids?, preview?}`，条件之间是**「与」**；什么都不给 = 全部。
`preview: true` 只返回命中清单与可腾出的字节数，不删任何东西。

```json
{"ok": true, "preview": true, "count": 12, "bytes": 8421376,
 "items": [{"sid": "snap_…", "kind": "capture", "created": "…", "label": "…", "tags": []}]}
```

**两步走是有意的**：快照永不自动清理（`enforce_retention` 不碰 `snapshots/`），
所以手动出口必须存在；而按标签批量删不可撤销，一步到位的按钮迟早误伤。
单条失败不中断，失败的 sid 原样返回（`failed`）。删一半停下来，用户既不知道删了哪些、
也不知道还剩哪些。

### `GET /api/snapshots/<id>/brief?lang=zh|en|ja` — 给外部 agent 的现成指令（`text/plain`）

产出的**不是数据，是"让 agent 自己来取数据"的说明**：本机实际端口 + 端点清单 + 该快照的
元数据摘要 + 分析任务。按档位切换任务措辞：B 档**显式禁止推测思考内容**，因为只给行为记录
却让模型讲心理活动就是在诱导编造。

> **自检**：新增快照字段要 bump `snapshot_store.SNAP_SCHEMA` 并同步此契约 + AI_USAGE +
> 界面导览。快照文件本身永不因版本被丢弃，只有索引会重建。

---

## 13. API 浏览面：人类可读渲染

本工具是双模式的：**人看 GUI（`/`），AI 走 `/api/*`**。这一节是给这两条通道之间开的一扇窗：
让人能在浏览器里亲眼核对 AI 那一侧拿到的是什么。原本返回 HTML 的只有 `/`，`/api/*` 一律 JSON、
`/api/ai-guide` 是 markdown 原文，于是「我把『复制给 AI 的一句话』发出去之后，agent 究竟读到了
什么」对用户全黑。

> ⚠️ **契约上最重要的一句：不带 `?format=html` 时，`/api/*` 的响应逐字节不变。**
> 这一节不改任何既有端点的出参。AI 消费方可以完全忽略本节的存在。

### `GET /view` — 浏览面首页

列出全部可 GET 的 `/api/*` 端点（**从 `app.url_map` 现取，不是硬编码清单**），分组、每条
一句话说明、每条一个可点链接。返回 `text/html`。

需要参数的端点（`/api/captures/<rid>`、`/api/snapshots/<id>/*`，以及靠 `?a=&b=` 传两个 sid 的
`/api/snapshots/diff`，共 10 条）给一行**可编辑的完整 URL**，预填的样例由后端从**本机真实数据**
里挑（`_view_sample_ids`：最近有数据那天的第一条 rid；快照优先挑**已经归纳过的录制快照**，因为
`/analysis`、`/subagents` 落在别的快照上打开是空的，而空页会被读成"端点坏了"）。挑不到才退回
参考写法，并在旁边如实标成「参考写法」（清单里的 `example_real=false`）。不标就是在骗人照抄一个
跑不通的地址。`/api/captures/<rid>` 的样例带 `date=`（历史日期不带 date 查不到），diff 的样例带齐
`a`/`b`：**样例的全部价值在于照抄就能跑**，少一个参数就退化成了另一种占位符。

`/api/captures/stream`（SSE 长连接）与 `/api/update/check`（会联网）列出但**有意不给链接**，
并在行内写明原因。藏起来就等于浏览面自己有盲区。反过来，`diff` 此前是有直链的，点下去必然
报错；**给一个注定失败的入口比留白更糟**，所以它改走输入框那条路。

页面外观跟随主界面的三套（`ccwa_ui_theme`，cookie + localStorage），顶栏那个三色开关写的是
同一对键：它只是同一个设置的第二个入口，不是另一份独立的设置。

### `?format=html` — 任意 `/api/*` GET 端点的渲染视图

在任何 GET 端点后加 `format=html`，返回渲染后的 `text/html` 而不是 JSON：

```
GET /api/captures?date=2026-08-15&limit=20&format=html   → 表格
GET /api/captures/<id>?date=2026-08-15&format=html       → 折叠树
GET /api/ai-guide?format=html                            → 排好版的说明书
```

| 行为 | 说明 |
|---|---|
| 生效条件 | `GET` + 路径以 `/api/` 开头 + 响应 `content-type` 是 `application/json` 或 `text/markdown` |
| 不生效 | POST 等非 GET、代理 catch-all 路径、流式响应（SSE）、其他 content-type，一律原样返回 |
| 状态码 | 沿用原响应（404 也会被渲染出来看，这是有意的） |
| 数据保真 | 页面内以 `<script id="payload" type="application/json">` 内嵌**原样字节**，`<` 转义成 `<`（等价变换）。页面顶部同时给出实际 URL、HTTP 状态码、响应字节数与「原始 JSON」链接 |
| 大响应 | 超过 4 MB 不渲染，页面写明字节数与上限并给出原始 JSON 入口。**不截半份给你看** |

数组元素同构且并集列数 ≤ 40 时渲染成可横向滚动的表格；超过则退回列表并在页面上写明原因
（**任何情况下都不砍列**）。长字符串折叠，但一律带「展开全文（N 字符）」。

不变量与理由见 [开发约定](../3-development/给AI的输出.md)「浏览面只呈现，不改变」；自测 `tests/view_selftest.py`。

---

## 14. 约定

- **headers_safe**：所有 headers 字段经脱敏，`authorization` / `x-api-key` / `anthropic-auth-token` 显示 `<redacted>`，列表/详情都不返回真实 token。**脱敏无条件生效，没有开关**（曾有个 `redact_headers` 配置项，但从未接线；260713 连开关一起删掉。提供"明文存 key"的选项本身就是危险，何况录制现在可被 AI 经 CLI 读取）。
- **时间格式**：ISO 8601 带毫秒，本地时区（`2026-07-05T22:43:12.345`）。
- **usage 字段名双轨**（重要，易踩坑）：
  - **录制文件 `{date}.jsonl` 与 `/api/captures/<id>` 完整 record**：写 Anthropic 全名（`input_tokens` / `cache_read_input_tokens` 等），由 `proxy._parse_sse` 直写上游返回
  - **`/api/captures` 列表、`/api/dag` 节点、`/api/captures/stream` SSE 摘要**：归一后短名（`input` / `output` / `cache_read` / `cache_creation`），由 `classifier.index_record` 经 `usage_norm`（唯一出处）转换
  - 前端 `templates/index.html` 自带 fallback（`ur.cache_read_input_tokens ?? ur.cache_read`）兼容两种形状，但**契约规定的列表/DAG 出参是短名**
- **lane_id 命名规则**：
  - 主线泳道：`s-<md5(session_id)[:8]>`（session_id 来自 `X-Claude-Code-Session-Id` 头，回落 `metadata.user_id` 内 session_id）
  - 子代理泳道：`agent-<md5(派生者id + 派生prompt前200字)[:8]>`（对齐命中时）或 `agent-<agent_fp>`（对齐未命中回落，agent_fp = system block[2] md5 短码）
  - 辅助调用：`aux`（所有会话的 title/security/count_tokens/compact/quota_probe/hook_eval/notify_eval/self_prompt/other 合一列）
- **kind 枚举**（唯一出处 `src/classifier.py` 的 `KIND_ORDER`）：`main` / `subagent` / `title` / `compact` / `security` / `count_tokens` / `quota_probe` / `hook_eval` / `notify_eval` / `self_prompt` / `other`。`quota_probe`（CC 配额嗅探：`user="quota"`+maxtok=1）与 `hook_eval`（StopConditions hook 评估）260802 前落 `other`、`notify_eval`（走开通知的状态判定：无工具 + system 含 `whether to notify the user`）260902 前落 `other`，现均固化；`self_prompt`（CC 自己发起的一整轮：建议补全 / 离开回顾 / 内部检索派发）260902 前判 `main`，现按 CC 自己的记录改判辅助（那三族在 jsonl 里没有 `promptId`）；其余未知形状仍落 `other`。完整语义见 [架构总览.md](../2-design/架构总览.md) "2.1 分类与 DAG"。
- **err_kind 枚举**（唯一出处 `src/proxy.py` 错误分类段）：`connect` / `timeout` / `http_error` / `upstream_4xx` / `upstream_5xx` / `stream_error`（HTTP 200 但 SSE 流内报错，260731 补）。
- **harness 声明面字段**（索引项，`IDX_SCHEMA=6` 起）：`beta`（`anthropic-beta` 拆成的特性数组，即 CC 声明启用了哪些协议扩展）/ `agent_id`（`x-claude-code-agent-id`，CC 给的子代理实例 ID）/ `ctx_mgmt` / `diagnostics` / `stop_seqs_n` / `thinking_budget`。这些是**发现录制盲区的信号源**，不是判别位。子代理判别仍以 system block[0] 计费头的 `cc_is_subagent` 为准（见 [开发约定.md](../3-development/开发约定.md) 子代理判别定案）。
- **大字段**：`request.body` / `response.content_blocks` 可能很大（MB 级），详情接口一次性返回；前端用虚拟滚动/折叠渲染。
- **错误透传**：上游 4xx/5xx 也要录（response 存原文 snippet），原样返回给 CC，不破坏 CC 错误处理。
- **路径前缀**：UI 所有路由必须 `/api/` 开头，否则会被代理 catch-all 当成上游流量转发。
  （例外只有页面：`/`、`/favicon.ico`、`/view`。加页面路由等于在代理面上多占一个路径，
  Anthropic 的 API 都在 `/v1/*` 下，目前不冲突，但**新增页面路由前先确认不撞上游路径**。）
- **未命中的 `/api/*` 一律 404，不透传上游**，响应形状是 `{error:"not_found", path, did_you_mean:[最接近的已注册端点, ≤3], hint}`。这一面的消费者主要是 agent，它按别处的惯例猜端点名很正常。实测 AI 分析本机录制时第一反应是去调惯例名 `status`（多数工具把代理状态端点挂在这个名字上，本项目的真名是 `/api/proxy/status`），而旧的 `{error, path}` 404 不给任何线索，拿到之后只能接着猜。`did_you_mean` 从 Flask 的 `url_map` **现算**（`app._nearest_api_routes`），**不维护第二份端点清单**：手抄一份迟早与路由对不上，而对不上的指路比没有指路更坏：它会把人指到一个不存在的端点上。相似度用 `difflib`，再叠一条"末段一致"加分（惯例名与 `/api/proxy/status` 的字面相似度并不高，但前者显然该被指向后者）；低于阈值就不给候选，宁可空着。`hint` 固定指向 `GET /api/ai-guide`（自描述说明书，无需源码），让一次 404 就能自己纠回来。
- **`format=html` 是保留 query 参数**：任何 GET 端点都不该把 `format` 用作业务参数，否则会
  与浏览面的渲染开关撞车。现有端点均未使用。

**本文档维护**：按[开发约定](../3-development/改动流程与文档.md)「文档维护：一个事实只在一处定义」的 SSOT（唯一出处）原则：枚举的唯一出处在各模块
docstring，本契约引用而不重复定义。改字段集必须 bump `IDX_SCHEMA` 并同步此契约 + AI_USAGE
+ 界面导览 + 架构总览四份文档的相关段。
