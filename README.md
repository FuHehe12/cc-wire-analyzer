# CC Wire Analyzer

CC Wire Analyzer 用来查看 Claude Code 与模型服务之间实际交换的信息。它在本机记录请求和响应，让你能检查模型收到了哪些提示词与工具结果、调用在哪里失败，以及时间和 Token 消耗在哪些环节。

当对话界面的提示不足以解释问题时，可以回到这里查原始记录：先找到相关请求，再读错误与返回内容，沿时间顺序检查重试和子代理调用，也可以保存快照作比较。人通过桌面界面查看；分析 Agent 可以通过本地 HTTP 接口查询同一批记录。

当前 `rewrite-0.5` 分支在设计支持多客户端、三种 LLM 协议的新版本：录制原始报文，解析为统一结构，重建有依据的会话与工具关系，再提供阅读、搜索、比较和查询。设计与旧版运行能力分别标明；程序尚未按新规格重写。

## 安装

从 [Releases](https://github.com/Fuhehe12/cc-wire-analyzer/releases/latest) 下载对应平台的安装包：

- **Windows**：下载 `…-windows.exe`，双击即可运行，无需安装。首次运行若被 Windows SmartScreen 拦下，点「更多信息」→「仍要运行」。
- **macOS**：下载 `…-macos.dmg`，双击打开，把应用拖入「应用程序」文件夹。首次打开如提示无法验证开发者，到「系统设置 → 隐私与安全性」点一次「仍要打开」。同名的 `.zip` 是应用内更新器使用的格式，首次安装请用 `.dmg`。

安装后的更新都在应用内完成：点「检查更新」，下载后一键换版并重启。

## 接下来读什么

**先读[总览](docs/总览.md)，再看[架构总览](docs/设计/架构总览.md)与[界面规格](docs/设计/界面规格.md)。** 本地 HTML 文档（`build/docs/index.html`，构建命令见下）将需求、设计、开发、测试和使用说明放在同一导航中。维护者可评审图表和功能范围，开发 AI 可按公共接口、模块设计、实施顺序和验收逐项开发。HTML 由源文件生成，不随仓库分发。

只有需要修改或核对某个细节时，再进入对应文件：

- 准备开发：读[本地工作约定](CONTRIBUTING.md)与[开发约定](docs/开发/开发约定.md)；仓库根的 CLAUDE.md 是维护者本机的目录说明，不随仓库分发。
- 让 Agent 操作已安装的软件：读 [AI_USAGE](docs/使用/AI_USAGE.md)。
- 查看最近变化或历史演进：读[变更记录](CHANGELOG.md)和[变更历史](CHANGELOG-history.md)。
- 查正文放在哪里：读[文档导航](docs/README.md)。

## 在本机运行

启动桌面应用：`uv run python src/desktop.py`。环境和测试命令见[本地工作约定](CONTRIBUTING.md)。

如果还没有生成 HTML，运行 `uv run python tools/build/build_docs.py`，再打开 `build/docs/index.html`。复制阅读时保留整个 `build/docs/` 目录。修改内容应回到 `docs/` 的源文件，重新构建。

软件更新从本仓库的 Release 页获取。
