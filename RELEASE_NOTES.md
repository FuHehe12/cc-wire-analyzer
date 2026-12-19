<!--
tag: v0.5.0-rc.5

这份文件只写一个版本：最近发布的那一版，或正在准备发布的那一版。发新版时整体覆盖，不累积历史。
GitHub Release 页的正文由 CI 从这里取（`-->` 之后到文件末尾原样发出），上面这行 tag 必须与本次
git tag 一致，不一致就发版失败。宁可让发版失败一次再重发，也不能拿上一版的说明发出去。

为什么单独一份：根目录两份 CHANGELOG 只用中文（本地自己看），而 GitHub 发布要三语。
内容与 CHANGELOG.md 当前版本段一一对应，但不带 `（issue …）` 指针，因为 `issues/` 不公开，
对站外读者是死链。写法规则见 `docs/操作/维护记录.md` 的「更新状态卡和发布说明」。
-->

## 中文

> **预发布说明**：本版本为 0.5 首个公开可下载预发布版（Pre-release），0.4 正式版（`v0.4.43`）不会通过应用内更新自动升级到此版本；如需试用请在本页手动下载。0.5 使用独立数据目录 `.cc-wire-analyzer-v05`，不读写 0.4 的录制数据。

### 本次修复与改进（v0.5.0-rc.5）

- **原生 Win32 权限控制与 Windows Server 2025 兼容**：Windows 下私密运行时文件权限收紧与当前用户 SID 读取改用原生 `advapi32` API，不再逐次拉起 `icacls.exe` / `whoami.exe` 子进程；同时修复 Windows Server 2025 管理员环境下替换用户配置文件时重复写入显式继承 ACE 的问题。
- **验证流水线提速**：全量自动验证支持按动态批次和隔离端口段并行运行，不删减任何测试用例。

### 0.5 预发布主要能力一览（含 rc.1 / rc.2）

- **全新 0.5 桌面界面**：四组顶部导航、可拖拽调整「上下 / 左右」分屏预览、连续阅读区语义着色（内置复制、JSON 格式化、翻译、AI 解读与保存快照）、胶囊筛选芯片、宽屏右侧分析抽屉，以及重绘的多泳道子代理 DAG 时序图。
- **多客户端与 `dsh 0.3+` 插件接入**：支持 Claude Code、OpenCode、DeepSeek Harness 等客户端的 Messages / Chat / Responses 协议录制；新增零依赖只读插件 `tools/dsh-plugin-ccwa/` 透传 `dsh` 会话、父子代理与压缩请求头；默认只兼容各客户端最新版本并取消「版本未核验」事前拦截。
- **Claude Code 压缩后预览与查询修复**：修复 `/compact` 或自动压缩断开上下文后首轮输入预览为空及 `<system-reminder>` 提醒块污染预览的问题。

---

## English

> **Pre-release notice**: This is the first downloadable 0.5 pre-release build. Existing 0.4 installations (`v0.4.43`) will **not** auto-upgrade to this release; download it manually from this page to try it. 0.5 stores data in its own `.cc-wire-analyzer-v05` directory without modifying 0.4 recordings.

### Fixes & Improvements (v0.5.0-rc.5)

- **Native Win32 DACL handling & Windows Server 2025 compatibility**: Replaced per-write `icacls.exe` / `whoami.exe` subprocesses with native Win32 security APIs (`OpenProcessToken` / `SetNamedSecurityInfoW`) to enforce a protected current-user-only DACL, and preserved exact user-config DACLs across `ReplaceFileW` without duplicating inherited ACEs on Windows Server 2025.
- **Faster verification pipeline**: Added isolated-port dynamic batch parallelism to `verify_all.py` without dropping any test cases.

### 0.5 Pre-release Highlights (including rc.1 / rc.2)

- **Redesigned 0.5 desktop UI**: Four top navigation groups, resizable vertical/horizontal split preview, semantic continuous reader (copy, JSON formatting, translate, AI explain, snapshot save), filter chips, wide-screen right analysis drawer, and multi-lane subagent DAG timeline.
- **Multi-client & `dsh 0.3+` plugin support**: Captures Messages, Chat, and Responses traffic for Claude Code, OpenCode, and DeepSeek Harness; adds the zero-dependency read-only `tools/dsh-plugin-ccwa/` plugin for `dsh` session/parent-session/compact header passthrough; targets latest client versions directly without a pre-launch version-unverified gate.
- **Claude Code post-compaction preview fixes**: Restores visible first-turn input previews after `/compact` context breaks and skips pure `<system-reminder>` sidecar blocks.

---

## 日本語

> **プレリリースのお知らせ**：本バージョンはダウンロード可能な 0.5 の最初のプレリリース版です。既存の 0.4（`v0.4.43`）からはアプリ内更新で自動アップグレードされません。お試しになる場合は本ページから手動でダウンロードしてください。0.5 は独立した `.cc-wire-analyzer-v05` ディレクトリを使用します。

### 今回の修正と改善（v0.5.0-rc.5）

- **ネイティブ Win32 権限管理と Windows Server 2025 対応**：書き込みごとの `icacls.exe` / `whoami.exe` 子プロセス起動をネイティブ Win32 セキュリティ API（`OpenProcessToken` / `SetNamedSecurityInfoW`）に置き換え、保護された単一ユーザー DACL を確実に設定。あわせて Windows Server 2025 上の `ReplaceFileW` で継承 ACE が明示 ACE として重複する問題を修正しました。
- **検証パイプラインの高速化**：テストケースを一切削減せず、分離ポート範囲による動的バッチ並列実行を `verify_all.py` に導入しました。

### 0.5 プレリリース主な機能（rc.1 / rc.2 を含む）

- **刷新された 0.5 デスクトップ UI**：4 グループのトップナビ、上下／左右切替・ドラッグ伸縮対応プレビュー、ロール別着色の連続リーダー（コピー・JSON 整形・翻訳・AI 解説・スナップショット保存）、フィルターチップ、ワイド画面の右分析ドロワー、マルチレーン DAG 時系列図。
- **複数クライアントおよび `dsh 0.3+` プラグイン対応**：Claude Code / OpenCode / DeepSeek Harness の Messages / Chat / Responses 通信を記録。読み取り専用・依存ゼロの `tools/dsh-plugin-ccwa/` プラグインで `dsh` のセッション／親セッション／圧縮ヘッダーを透過し、事前の「未検証バージョン」ブロックを廃止しました。
- **Claude Code 圧縮後プレビュー修正**：`/compact` による履歴断絶後の初回ターン入力プレビュー欠落や `<system-reminder>` の割り込みを修正しました。
