<!--
tag: v0.5.0-rc.6

这份文件只写一个版本：最近发布的那一版，或正在准备发布的那一版。发新版时整体覆盖，不累积历史。
GitHub Release 页的正文由 CI 从这里取（`-->` 之后到文件末尾原样发出），上面这行 tag 必须与本次
git tag 一致，不一致就发版失败。宁可让发版失败一次再重发，也不能拿上一版的说明发出去。

为什么单独一份：根目录两份 CHANGELOG 只用中文（本地自己看），而 GitHub 发布要三语。
内容与 CHANGELOG.md 当前版本段一一对应，但不带 `（issue …）` 指针，因为 `issues/` 不公开，
对站外读者是死链。写法规则见 `docs/操作/维护记录.md` 的「更新状态卡和发布说明」。
-->

## 中文

> **0.5 仍在开发中，预计还需约一个月完成。** Mac 版合并查看多个来源时，摘要列可能只显示步骤编号。打开请求仍可查看正文和回复。

**v0.5.0-rc.6 是手动下载的测试版。** 正式版仍为 v0.4.43，应用内更新不会自动安装此测试版。0.5 使用独立的数据目录。已有 0.5 用户请先停止录制、释放线路并退出旧服务，再启动新版本。

- **Windows** 下载 `cc-wire-analyzer-v0.5.0-rc.6-windows.exe`，双击运行。
- **macOS** 下载 `cc-wire-analyzer-v0.5.0-rc.6-macos.dmg`，打开后把应用拖进“应用程序”。同名 ZIP 供更新器使用。
- 下载后可用 `SHA256SUMS.txt` 核对文件。

### 录制与临时配置

- 按日删除或缩短保留期时，预览会列出受影响的星标、请求备注和会话备注数。确认前标注有变化，需要重新预览。
- Windows 会短暂重试被占用的录制目录。如果还没移动任何日期，就保留原录制并提示重新预览。如果已移动部分日期，重启后会继续完成原任务。
- 客户端启动中断时，先确认客户端已退出并释放相关线路，再到「设置 → 接入」清理该次启动的临时配置。已改动的文件会保留。
- 启动客户端后立即刷新线路。Mac 的启动记录会显示启动器进程号，并提示何时需要手动释放线路。

### 桌面与数据管理

- 改善窗口启动、关闭和更新交接。新版进入工作区后才报告就绪。Windows 会重试短暂被占用的安装记录，macOS 异常退出后会尝试复用已空闲的原端口。
- 解决 Mac 保存对话框返回单一路径时无法保存的问题。导出成功后待保存提示会消失，也能另存一份。
- 保留天数可连续输入多位数字，改回原值后会清除未保存提示。换版确认会保留滚动位置。停止服务和换版前会等即将结束的维护工作完成，再核对占用情况。
- 导入预览的确认和关闭按钮不再被遮挡。冲突数量显示在按钮旁。导入完成后来源列表自动刷新并保留原选择，切换来源后可在请求页直接应用范围。

### 查询、时序与统计

- 减少启动、筛选、搜索、请求比较和长会话工具分组时的重复读取。旧索引仍可使用。等待重建时可点「查看任务」跟踪进度，同时打开请求页和会话页不会再互相覆盖索引。
- 修复「全部来源」首次查询偶发报错。时间选择「全部」时保留证据不完整的记录及其标记。工具详情和结果沿用原列表快照。
- 恢复统计页和三种语言的线程 ID 分组。会话时序图会把已确认的子会话放在独立泳道中。
- 改进 Claude Code 任务、定时任务、思考计数和连续压缩的识别。OpenCode 的标题请求与跨日通知不再误拆轮次。dsh 的会话、技能和子任务提示不会遮住输入预览。

---

## English

> **Development of 0.5 is still underway. We estimate about one more month of work.** On macOS, the summary column may show only step numbers when you view multiple sources together. Open a request to read its full text and response.

**v0.5.0-rc.6 is a pre-release for manual download.** The stable release remains v0.4.43. In-app updates will not install this build automatically. Version 0.5 uses a separate data directory. If you already use 0.5, stop recording, release forwarding lines and exit the old service before starting the new build.

- **Windows** — Download and run `cc-wire-analyzer-v0.5.0-rc.6-windows.exe`.
- **macOS** — Open `cc-wire-analyzer-v0.5.0-rc.6-macos.dmg` and drag the app into Applications. The ZIP is for the updater.
- Use `SHA256SUMS.txt` to verify the downloaded files.

### Recordings and temporary settings

- Before deleting recordings by date or shortening retention, review the number of affected stars, request notes and session notes. Changes to those annotations require a fresh preview.
- Windows briefly retries locked recording folders. If no dates have moved, recordings stay in place and you can preview again. If some dates have moved, restarting resumes the original operation.
- After an interrupted client launch, confirm that the client has exited and release its forwarding lines. You can then remove that launch’s temporary settings under Settings → Connect. Edited files are kept.
- Forwarding lines refresh immediately after launch. On Mac, launch history shows the launcher PID and tells you when to release a line manually.

### Desktop and data management

- Improved window startup, shutdown and update handoff. The new window reports readiness after the workspace opens. Windows retries briefly locked installation records. After an unexpected exit, macOS tries to reuse the previous port when available.
- Fixed saving on Mac when the native dialog returns a single path. Saving an export clears the pending prompt and still allows another copy.
- Retention accepts multi-digit input. Restoring the original value clears the unsaved indicator. Update confirmation preserves scroll position. Shutdown and updates briefly wait for maintenance to finish and recheck activity.
- Import preview keeps the confirm and close controls accessible and shows the conflict count beside them. The source list refreshes after import without changing the selection. Apply a new source directly on the Requests page.

### Queries, timelines and statistics

- Reduced repeated work during startup, filtering, searches, request comparisons and tool grouping in long sessions. Existing indexes remain usable. Track rebuilds from the task view. Opening requests and sessions together no longer causes one index to overwrite the other.
- Fixed an intermittent error on the first query across all sources. The full time range includes incomplete records with their warnings. Tool details and results use the original list snapshot.
- Restored statistics and grouping by thread ID in all three languages. Confirmed child sessions have separate lanes in the timeline.
- Improved recognition of Claude Code tasks, scheduled tasks, thinking counts and repeated compaction. OpenCode title requests and date changes no longer split turns incorrectly. dsh session, skill and subtask notices no longer obscure input previews.

---

## 日本語

> **0.5 は開発中で、完成まであと約 1 か月を見込んでいます。** Mac 版では複数のソースをまとめて表示すると、概要欄にステップ番号しか表示されないことがあります。リクエストを開くと本文と応答を確認できます。

**v0.5.0-rc.6 は手動でダウンロードするテスト版です。** 正式版は引き続き v0.4.43 です。アプリ内の自動更新ではこのテスト版はインストールされません。0.5 は専用のデータフォルダーを使用します。すでに 0.5 をお使いの場合は、記録を停止し、転送経路を解放して旧サービスを終了してから新版を起動してください。

- **Windows** では `cc-wire-analyzer-v0.5.0-rc.6-windows.exe` をダウンロードして実行します。
- **macOS** では `cc-wire-analyzer-v0.5.0-rc.6-macos.dmg` を開き、アプリを「アプリケーション」にドラッグします。ZIP は更新用です。
- ダウンロードしたファイルは `SHA256SUMS.txt` で照合できます。

### 記録と一時設定

- 日付単位での削除や保存期間の短縮に先立ち、影響を受けるスター、リクエストメモ、セッションメモの件数を確認できます。対象のメモやスターが変わった場合は再度プレビューが必要です。
- Windows で記録フォルダーが使用中の場合は短時間だけ再試行します。移動前なら記録を残し、再度プレビューを促します。一部の日付を移動済みなら再起動後に元の処理を再開します。
- クライアントの起動が中断した場合、終了を確認して関連する転送経路を解放すると、「設定 → 接続」でその起動時の一時設定を削除できます。変更済みのファイルは残ります。
- クライアントの起動直後に経路一覧を更新します。Mac では起動履歴にランチャーのプロセス ID と手動で経路を解放するタイミングを表示します。

### デスクトップとデータ管理

- ウィンドウの起動、終了、更新時の引き継ぎを改善しました。新版は作業画面が開いてから準備完了を通知します。Windows ではインストール記録が使用中の場合に再試行し、macOS では異常終了後に以前のポートが空いていれば再利用を試みます。
- Mac の保存ダイアログが単一のパスを返した場合の保存エラーを修正しました。エクスポートを保存すると未保存の表示が消え、別名でも保存できます。
- 保存日数を複数桁入力でき、元の値に戻すと未保存の表示が消えます。更新の確認時にスクロール位置を保持します。サービス終了時や更新前に、完了間近の保守処理を少し待ってから使用状況を再確認します。
- インポートのプレビューで確認ボタンと閉じるボタンが隠れず、競合件数も表示されます。インポート後は現在の選択を保ってデータソース一覧を更新します。リクエスト画面でソースの変更を直接適用できます。

### 検索、タイムライン、統計

- 起動、絞り込み、検索、リクエスト比較、長いセッションのツール集計で重複処理を減らしました。既存のインデックスも引き続き使用できます。再構築はタスク画面で追跡でき、リクエストとセッションを同時に開いてもインデックスが上書きされません。
- 全ソースの初回検索でまれに発生するエラーを修正しました。全期間を選ぶと不完全な記録も警告付きで表示します。ツールの詳細と結果には元の一覧と同じスナップショットを使用します。
- 統計画面を復旧し、3 言語すべてでスレッド ID ごとに集計できるようにしました。確認済みの子セッションはタイムラインの別レーンに表示します。
- Claude Code のタスク、定期実行、思考量、連続圧縮の識別を改善しました。OpenCode のタイトル生成や日付変更でターンが誤って分割されず、dsh のセッション、スキル、サブタスクの通知で入力プレビューが隠れなくなりました。
