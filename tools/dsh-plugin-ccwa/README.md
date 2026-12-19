# ccwa-dsh-plugin（DeepSeek Harness 0.3+ 接入插件）

面向 DeepSeek Harness（`dsh 0.3.x`）的轻量只读 Cordis 插件。只负责透传真实的会话、子代理父会话与压缩标识请求头，**不修改提示词正文、工具定义、模型参数或登录凭据**。

## 透传的请求头

| 请求头 | 来源 | 作用 |
|---|---|---|
| `x-deepseek-harness-session-id` | `request.sessionId`（第三方 `llm-pi-ai` 线路补齐；官方 `llm-deepseek` 原生已带） | CCWA 归并同一场会话的多轮对话 |
| `x-deepseek-harness-parent-session-id` | `ctx.agents.get(sessionId).session.header.parentSession`（仅当 `origin === 'subagent'`） | CCWA 建立父子会话关系并绘制多泳道 DAG 图 |
| `x-deepseek-harness-compact` | `request.purpose === 'compaction'` 时设为 `1`（官方 `llm-deepseek` 原生已带） | CCWA 将压缩请求单列为 `compact`，不混入普通轮次 |

## 安装与使用

### 1. 在 CCWA 中登记手动转发线路

打开 CCWA「设置 → 接入」，登记一条指向实际模型上游的手动线路并开启录制，复制代理地址（例如 `http://127.0.0.1:5150/r/<line_id>`）。

### 2. 安装插件到 `dsh` 档案

```powershell
dsh plugin --profile tui add "D:\Projects\CCWA\main\program\tools\dsh-plugin-ccwa"
```

（把 `tui` 替换为你实际使用的 profile 名称，如 `web`、`headless`。）

### 3. 配合 `--patch` 将模型路由指向 CCWA 代理

新建一份临时 `ccwa.patch.yml`（不改动用户原有配置，用 `insert:` 挂载本插件）：

```yaml
# 1) 启用本插件透传会话与子代理请求头
- insert:
    - id: ccwa-wire-headers
      name: ccwa-dsh-plugin

# 2) 按实际使用的模型线路把 baseURL 指向 CCWA 手动线路代理地址
#
#    示例 A：官方 DeepSeek API Key 线路（Messages 协议）
# - id: llm-deepseek
#   config:
#     baseURL: http://127.0.0.1:5150/r/<your-deepseek-line-id>
#
#    示例 B：官方 DeepSeek 账号登录线路（需显式放行本地回环地址）
# - id: deepseek-auth
#   config:
#     allowLoopbackHttp: true
# - id: llm-deepseek-account
#   config:
#     baseURL: http://127.0.0.1:5150/r/<your-deepseek-line-id>
#
#    示例 C：pi-ai 第三方模型线路（如 GLM / OpenAI 兼容）
# - id: llm-pi-ai
#   config:
#     providers:
#       glm:
#         api: openai-completions
#         baseURL: http://127.0.0.1:5150/r/<your-glm-line-id>
#         apiKeyEnv: GLM_API_KEY
#         models:
#           - id: glm-4.7
```

启动 `dsh` 时带上 `--patch`：

```powershell
dsh tui --patch .\ccwa.patch.yml
```

关闭录制或不再需要抓包时，去掉 `--patch` 即可恢复直连，原有配置与凭据无损。
