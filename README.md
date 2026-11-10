# CC Wire Analyzer

CC Wire Analyzer 用来查看 Agent 客户端（Claude Code、opencode、dsh 等）与模型服务之间实际交换的信息。它在本机记录请求和响应，让你能检查模型收到了哪些提示词与工具结果、调用在哪里失败，以及时间和 Token 消耗在哪些环节。

当对话界面的提示不足以解释问题时，可以回到这里查原始记录：先找到相关请求，再读错误与返回内容，沿时间顺序检查重试和子代理调用，也可以保存快照作比较。人通过桌面界面查看；分析 Agent 可以通过本地 HTTP 接口查询同一批记录。

仓库里的源码已是 0.5：独立转发服务、三种协议解析、会话目录与局部时序、全景报文阅读及分析和存储工具，正在整体验收，尚未发布。正式 Release 仍是 0.4.43；0.4 源码已归档到工作区 `archive/program-0.4-261110/`，当前仓库只维护 0.5，旧版资料和运行旧版的办法从该归档与 tag `v0.4.43` 查阅。

## 安装

从 [Releases](https://github.com/Fuhehe12/cc-wire-analyzer/releases/latest) 下载对应平台的安装包：

- **Windows**：下载 `…-windows.exe`，双击即可运行，无需安装。首次运行若被 Windows SmartScreen 拦下，点「更多信息」→「仍要运行」。
- **macOS**：下载 `…-macos.dmg`，双击打开，把应用拖入「应用程序」文件夹。首次打开如提示无法验证开发者，到「系统设置 → 隐私与安全性」点一次「仍要打开」。同名的 `.zip` 是应用内更新器使用的格式，首次安装请用 `.dmg`。

0.5 的应用内更新必须取得校验清单且 SHA-256 匹配才允许替换；正式下载页的版本与 0.5 验收状态分别记录。

## 接下来读什么

**程序的使用与开发从[文档导航](docs/README.md)进入。** 工程工作区的 planning 项目正在从用户编写的概念设计展开新方案，阅读入口为 `../planning/docs/AI_文件体系.md`。旧需求与设计已完整归档，可按功能编号查阅。具有完整工作区时，构建统一阅读站可同时查看方案、操作和使用说明；HTML 为生成物，不作为另一份可编辑原件。

只有需要修改或核对某个细节时，再进入对应文件：

- 准备开发：读[维护入口](CONTRIBUTING.md)与[开发和验证步骤](docs/操作/开发与验证.md)；仓库根 CLAUDE.md、CHANGELOG.md 与 Git、issue 承担本机维护与历史查阅。
- 使用新程序：读[0.5 快速上手](docs/使用/0.5快速上手.md)；让 Agent 查询记录：读[0.5 Agent 使用](docs/使用/0.5Agent使用.md)。旧版资料按[维护记录](docs/操作/维护记录.md)中的方法查阅对应历史。
- 查看最近变化或历史演进：读[变更记录](CHANGELOG.md)和[变更历史](CHANGELOG-history.md)。
- 查正文放在哪里：读[文档导航](docs/README.md)。

## 在本机运行

启动桌面应用：`uv run python src/main.py`；只启动后台服务：`uv run python src/main.py serve`。环境和测试命令见[本地工作约定](CONTRIBUTING.md)。

如果还没有生成 HTML，运行 `uv run python tools/build/build_docs.py`，再打开 `build/docs/index.html`。复制阅读时保留整个 `build/docs/` 目录。修改内容回到所属项目的原件后重新构建。完整工作区使用 `uv run python tools/build/build_docs.py --planning-root ../planning`，输出在 `build/workspace-docs/`。

软件更新从本仓库的 Release 页获取。
