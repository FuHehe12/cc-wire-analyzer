<!--
tag: v0.5.0-rc.2

这份文件只写一个版本：最近发布的那一版，或正在准备发布的那一版。发新版时整体覆盖，不累积历史。
GitHub Release 页的正文由 CI 从这里取（`-->` 之后到文件末尾原样发出），上面这行 tag 必须与本次
git tag 一致，不一致就发版失败。宁可让发版失败一次再重发，也不能拿上一版的说明发出去。

为什么单独一份：根目录两份 CHANGELOG 只用中文（本地自己看），而 GitHub 发布要三语。
内容与 CHANGELOG.md 当前版本段一一对应，但不带 `（issue …）` 指针，因为 `issues/` 不公开，
对站外读者是死链。写法规则见 `docs/操作/维护记录.md` 的「更新状态卡和发布说明」。
-->

## 中文

> **预发布说明**：本版本为 0.5 预发布更新（Pre-release），0.4 正式版（`v0.4.43`）不会通过应用内更新自动升级到此版本；如需试用请在本页手动下载。

### 新增

- **DeepSeek Harness (`dsh 0.3+`) 官方插件接入与会话/子代理透传**：
  - 在 `tools/dsh-plugin-ccwa/` 提供零依赖只读 Cordis 插件，通过 `dsh` 官方的 `llm-pi-ai/request-headers` 与 `deepseekLlmApiExtensions.registerHeader` 扩展点透传会话、父子代理和压缩标识请求头，绝不修改提示词、工具定义或凭据；
  - CCWA 后端同步支持解析 `x-deepseek-harness-parent-session-id` 与 `x-deepseek-harness-compact`，可直接为 `dsh` 绘制多轮对话与子代理泳道 DAG 图。

### 修复

- **修复 Claude Code 压缩后首轮预览为空**：上下文压缩（`/compact` 或自动压缩）导致历史断链后，首轮不再丢失输入预览，而是保留可见用户输入并如实标明预览依据。
- **修复提醒块遮挡轮次预览与二次压缩归类**：提取轮次预览时自动跳过纯 `<system-reminder>` 附注块并剥离内联提醒前缀；上下文断开后的二次压缩请求也能准确识别为 `compact`，不混入普通轮次。

---

## English

> **Pre-release notice**: This is a 0.5 pre-release build. Existing 0.4 installations (`v0.4.43`) will **not** auto-upgrade to this release; download it manually from this page to try it.

### Added

- **DeepSeek Harness (`dsh 0.3+`) plugin & session/subagent header passthrough**:
  - Added a zero-dependency read-only Cordis plugin under `tools/dsh-plugin-ccwa/` using `dsh`'s official `llm-pi-ai/request-headers` waterfall and `deepseekLlmApiExtensions.registerHeader` APIs to forward session, parent-session, and compaction headers without modifying prompts, tools, or credentials;
  - Added CCWA backend parsing for `x-deepseek-harness-parent-session-id` and `x-deepseek-harness-compact` so `dsh` traffic renders multi-turn conversations, compaction nodes, and subagent swimlane DAGs.

### Fixed

- **Fixed empty first-turn preview after Claude Code compaction**: Turns starting after `/compact` or auto-compaction now retain their visible user input preview and honestly report `last_visible_user_text` as the preview basis.
- **Fixed `<system-reminder>` prefixes crowding turn previews and post-break compaction classification**: Turn previews now skip pure reminder sidecar blocks and strip inline reminder prefixes, while subsequent compaction requests after a context break continue to classify cleanly as `compact`.

---

## 日本語

> **プレリリースのお知らせ**：本バージョンは 0.5 のプレリリース版です。既存の 0.4（`v0.4.43`）からはアプリ内更新で自動アップグレードされません。お試しになる場合は本ページから手動でダウンロードしてください。

### 追加

- **DeepSeek Harness（`dsh 0.3+`）向け公式プラグインとセッション／サブエージェント識別子の透過**：
  - `tools/dsh-plugin-ccwa/` に依存ゼロ・読み取り専用の Cordis プラグインを追加し、`dsh` 公式の `llm-pi-ai/request-headers` および `deepseekLlmApiExtensions.registerHeader` を通じてセッション・親セッション・圧縮ヘッダーを透過（プロンプトやツール定義・認証情報は一切変更しません）；
  - CCWA バックエンドで `x-deepseek-harness-parent-session-id` と `x-deepseek-harness-compact` の解析に対応し、`dsh` でも複数ターン・圧縮ノード・サブエージェントのスイムレーン DAG を表示できるようになりました。

### 修正

- **Claude Code の圧縮直後に最初のターンプレビューが空になる問題を修正**：`/compact` や自動圧縮による履歴断絶後も、可視ユーザー入力のプレビューを保持し、根拠として `last_visible_user_text` を明示します。
- **`<system-reminder>` がターンプレビューを覆う問題とコンテキスト断絶後の再圧縮分類を修正**：純粋なリマインダー付記ブロックをスキップし、インラインの前置リマインダーを取り除いた上で、断絶後の再圧縮リクエストも正しく `compact` として分類します。
