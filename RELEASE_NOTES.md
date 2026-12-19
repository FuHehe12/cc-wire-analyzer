<!--
tag: v0.5.0-rc.1

这份文件只写一个版本：最近发布的那一版，或正在准备发布的那一版。发新版时整体覆盖，不累积历史。
GitHub Release 页的正文由 CI 从这里取（`-->` 之后到文件末尾原样发出），上面这行 tag 必须与本次
git tag 一致，不一致就发版失败。宁可让发版失败一次再重发，也不能拿上一版的说明发出去。

为什么单独一份：根目录两份 CHANGELOG 只用中文（本地自己看），而 GitHub 发布要三语。
内容与 CHANGELOG.md 当前版本段一一对应，但不带 `（issue …）` 指针，因为 `issues/` 不公开，
对站外读者是死链。写法规则见 `docs/操作/维护记录.md` 的「更新状态卡和发布说明」。
-->

## 中文

> **预发布说明**：本版本为 0.5 首个公开预发布版（Pre-release），0.4 正式版（`v0.4.43`）不会通过应用内更新自动升级到此版本；如需试用请在本页手动下载。0.5 使用独立数据目录（`.cc-wire-analyzer-v05`），不会覆盖或修改 0.4 数据。

### 新增

- **全新 0.5 协议录制与分析引擎**：同时支持 Claude Code、OpenCode、DeepSeek Harness (`dsh`) 等客户端的 Messages、Chat、Responses 三种协议，原样转发并完整保存原始请求与响应报文。
- **重设计的桌面界面与泳道 DAG 时序图**：
  - 现代浅色/深色无框布局，支持拖拽调整分屏比例与「上下 / 左右」分屏切换；
  - 连续阅读区按用户、助手、思考、工具、系统角色语义着色，内置复制、JSON 格式化、模型翻译、AI 解读与保存快照；
  - 筛选面板升级为可点选胶囊标签芯片，工具与分析详情在宽屏下固定在右侧抽屉；
  - 会话页重绘为多泳道 DAG 时序图，点选会话即展开整场主线与子代理泳道连线，并支持从请求预览一键定位所属会话。
- **工作台分析与数据管理**：支持全文检索、工具调用轨迹、统计、耗时、上下文变化、失败聚合、协议盲区、指令来源与任意两步对比（含完整工具定义对比）；支持按来源与日期导出、导入、删除预览和保留期设置。
- **Agent HTTP / CLI 分析接口**：同一套底层录制可供分析 Agent 通过本机 HTTP 接口和命令行查询，支持统一线程身份（`thread_id`）、分页续读、备注与标签。
- **更稳妥的接入与更新**：支持客户端启动档案、手动线路与 Claude Code 全局接管（含配置体检与一键还原）；应用内更新强制校验完整性并支持失败恢复。

### 变更

- **只兼容最新版客户端，取消「版本未核验」拦截**：不再维护固定老版本白名单，也不再弹出版本未核验告警；遇到真实配置或依赖读取失败时直接报具体原因。Windows 下 OpenCode 默认通过受管私有服务启动。
- **增量索引与跨日查询优化**：首次建库与持续录制大幅减少重复索引，流式长响应、多会话查询和跨日分页更顺畅。
- **独立数据目录与全新图标**：数据存放在 `.cc-wire-analyzer-v05`，旧 0.4 录制可通过 `convert-legacy` 命令转换后导入；应用图标更新为光谱镜片。

### 已知限制（预发布范围）

- macOS 实机原生窗口、程序坞图标、文件对话框及应用内换版尚未在物理 Mac 上完成最终走查（双平台产物由 CI 构建并通过冒烟测试）。
- `dsh 0.3.x` 因配置插件架构变化，本版请继续使用手动线路录制，后续将提供官方插件接入。

---

## English

> **Pre-release notice**: This is the first public pre-release of 0.5. Existing 0.4 installations (`v0.4.43`) will **not** auto-upgrade to this build; download it manually from this page to try it. 0.5 uses a separate data directory (`.cc-wire-analyzer-v05`) and leaves 0.4 recordings untouched.

### Added

- **New 0.5 wire capture & analysis engine**: Records Messages, Chat, and Responses traffic for Claude Code, OpenCode, DeepSeek Harness (`dsh`), and manual routes while forwarding unmodified bytes.
- **Redesigned desktop UI & swimlane DAG timeline**:
  - Modern frameless light/dark themes with draggable split panes and vertical/side-by-side layout toggle;
  - Role-colored continuous reader with inline copy, safe JSON formatting, model translation, AI explanation, and prompt snapshot saving;
  - Clickable filter chips and a sticky right-hand detail drawer for tools and analysis views;
  - Redesigned multi-lane swimlane DAG graph that opens automatically on session selection, with a direct jump-to-conversation button from request previews.
- **Workbench analytics & data lifecycle**: Full-text search, tool call inspection, usage stats, timing, context changes, error aggregation, protocol blindspots, instruction sources, two-step diffing (including full tool definitions), export/import bundles, delete previews, and retention policies.
- **Agent HTTP / CLI query surface**: Shared read-only HTTP and CLI access with unified `thread_id` identity, bounded pagination, annotations, and tags.
- **Safer client onboarding & verified updates**: Launch profiles, manual routes, Claude Code global takeover with read-only health checks and one-click restore, plus checksum-verified in-app updates with recovery.

### Changed

- **Latest-client baseline without unverified-version gates**: Removed pinned legacy version whitelists and pre-launch "unverified version" warnings; real configuration or startup failures still report their exact cause. Windows OpenCode launches use the managed private server by default.
- **Faster incremental indexing & cross-day pagination**: Reduced redundant re-indexing during continuous capture, improved streaming source-ref budgets, and reused read connections across paginated `steps.list` scans.
- **Isolated data directory & refreshed icon**: Stores data in `.cc-wire-analyzer-v05` (convert 0.4 data with `convert-legacy` before importing); refreshed the app icon to the spectral lens design.

### Known Limitations (Pre-release)

- Physical macOS verification (native window, Dock icon, file dialogs, and in-app update swap) is still pending; CI builds and smoke-tests both platforms.
- DeepSeek Harness (`dsh 0.3.x`) changed its internal settings plugin layout; use a manual forwarding route in this pre-release until the dedicated plugin adapter lands.

---

## 日本語

> **プレリリースのお知らせ**：本バージョンは 0.5 の初回公開プレリリースです。既存の 0.4（`v0.4.43`）からはアプリ内更新で自動アップグレードされません。お試しになる場合は本ページから手動でダウンロードしてください。0.5 は独立したデータディレクトリ（`.cc-wire-analyzer-v05`）を使用し、0.4 の記録には触れません。

### 追加

- **新しい 0.5 プロトコル記録・解析エンジン**：Claude Code、OpenCode、DeepSeek Harness（`dsh`）などの Messages / Chat / Responses 通信を原文のまま転送・記録します。
- **デスクトップ UI 刷新とスイムレーン DAG 時系列グラフ**：
  - モダンなライト／ダークのフレームレス外観、ドラッグ可能な分割ペインと上下／左右レイアウト切替；
  - 役割別に色分けされた連続閲覧ビュー（コピー、安全な JSON 整形、翻訳、AI 解説、スナップショット保存を直接実行可能）；
  - クリック選択できるフィルターチップと、ツール・分析詳細の右側ドロワー表示；
  - セッション選択時に自動展開される多レーン DAG 時系列図と、リクエストプレビューからの会話ジャンプ機能。
- **分析ワークベンチとデータ管理**：全文検索、ツール呼び出し、統計、所要時間、コンテキスト変化、エラー集約、プロトコル盲点、指示出典、2 ステップ間の差分比較（ツール定義比較を含む）、エクスポート／インポート、削除プレビュー、保持期間設定に対応。
- **Agent 向け HTTP / CLI 解析インターフェース**：統一 `thread_id`、ページング続読、メモ・タグ付きの同一データ照会を提供。
- **安全なクライアント接続と検証済みアップデート**：起動プロファイル、手動ルート、Claude Code の全体切替（設定点検・ワンクリック復元付き）、チェックサム検証と失敗復旧を備えたアプリ内更新。

### 変更

- **最新版クライアント基準への一本化と未検証警告の廃止**：固定の旧バージョンホワイトリストと事前ブロック警告を撤廃し、設定や起動に実際の問題がある場合のみ具体的な原因を通知します。Windows 版 OpenCode は既定で専用プライベートサーバー経由で起動します。
- **増分インデックスと日跨ぎページングの改善**：連続記録中の再索引を削減し、ストリーム応答の参照予算と日跨ぎ検索のページングを改善しました。
- **独立データディレクトリと新アイコン**：データは `.cc-wire-analyzer-v05` に保存されます（0.4 データは `convert-legacy` で変換後にインポート）。アプリアイコンをスペクトルレンズに刷新しました。

### 既知の制限（プレリリース）

- macOS 実機でのネイティブウィンドウ・Dock アイコン・ファイルダイアログ・アプリ内更新の最終確認は未実施です（両プラットフォームのビルドとスモークテストは CI で実行されます）。
- `dsh 0.3.x` は内部設定プラグイン構造が変更されたため、本プレリリースでは手動ルートをご利用ください（専用プラグイン連携は次期対応予定です）。
