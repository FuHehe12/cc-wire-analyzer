# CC Wire Analyzer

CC Wire Analyzer 用来查看 Agent 客户端（Claude Code、opencode、dsh 等）与模型服务之间实际交换的信息。它在本机记录请求和响应，让你能检查模型收到了哪些提示词与工具结果、调用在哪里失败，以及时间和 Token 消耗在哪些环节。

当对话界面的提示不足以解释问题时，可以回到这里查原始记录：先找到相关请求，再读错误与返回内容，沿时间顺序检查重试和子代理调用，也可以保存快照作比较。人通过桌面界面查看；分析 Agent 可以通过本地 HTTP 接口查询同一批记录。

仓库里的源码已是 0.5：独立转发服务、三种协议解析、会话目录与局部时序、全景报文阅读及分析和存储工具，正在整体验收，尚未发布。正式 Release 仍是 0.4.43，两者使用各自的说明。

## 安装

从 [Releases](https://github.com/Fuhehe12/cc-wire-analyzer/releases/latest) 下载对应平台的安装包：

- **Windows**：下载 `…-windows.exe`，双击即可运行，无需安装。首次运行若被 Windows SmartScreen 拦下，点「更多信息」→「仍要运行」。
- **macOS**：下载 `…-macos.dmg`，双击打开，把应用拖入「应用程序」文件夹。首次打开如提示无法验证开发者，到「系统设置 → 隐私与安全性」点一次「仍要打开」。同名的 `.zip` 是应用内更新器使用的格式，首次安装请用 `.dmg`。

0.5 的应用内更新必须取得校验清单且 SHA-256 匹配才允许替换；正式下载页的版本与 0.5 验收状态分别记录。

## 接下来读什么

**先读[总览](docs/总览.md)，再看[架构总览](docs/设计/架构总览.md)与[界面规格](docs/设计/界面规格.md)。** 本地 HTML 文档（`build/docs/index.html`，构建命令见下）将需求、设计、开发、测试和使用说明放在同一导航中。维护者可评审图表和功能范围，开发 AI 可按公共接口、模块设计、实施顺序和验收逐项开发。HTML 由源文件生成，不随仓库分发。

只有需要修改或核对某个细节时，再进入对应文件：

- 准备开发：读[本地工作约定](CONTRIBUTING.md)与[开发约定](docs/开发/开发约定.md)；仓库根的 CLAUDE.md 是维护者本机的目录说明，不随仓库分发。
- 使用新程序：读[0.5 快速上手](docs/使用/0.5快速上手.md)；让 Agent 查询记录：读[0.5 Agent 使用](docs/使用/0.5Agent使用.md)。0.4 安装版仍读 [AI_USAGE](docs/使用/AI_USAGE.md)。
- 查看最近变化或历史演进：读[变更记录](CHANGELOG.md)和[变更历史](CHANGELOG-history.md)。
- 查正文放在哪里：读[文档导航](docs/README.md)。

## 在本机运行

启动桌面应用：`uv run python src/main.py`；只启动后台服务：`uv run python src/main.py serve`。环境和测试命令见[本地工作约定](CONTRIBUTING.md)。

如果还没有生成 HTML，运行 `uv run python tools/build/build_docs.py`，再打开 `build/docs/index.html`。复制阅读时保留整个 `build/docs/` 目录。修改内容应回到 `docs/` 的源文件，重新构建。

软件更新从本仓库的 Release 页获取。
