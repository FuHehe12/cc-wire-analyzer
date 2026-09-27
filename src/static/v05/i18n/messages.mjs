// feature_ids: APP-02, NFR-08
// Interface text only. Recorded content is never translated by this catalog.
const rows = {
  loading: ['正在读取…', 'Loading…', '読み込み中…'],
  refreshing: ['正在刷新，仍显示上次结果', 'Refreshing; previous results remain visible', '更新中。前回の結果を表示しています'],
  empty: ['此范围没有请求', 'No requests in this scope', 'この範囲にリクエストはありません'],
  partial: ['部分结果，仍有未完成或不可用数据', 'Partial results; some data is pending or unavailable', '一部の結果。未完了または利用不可のデータがあります'],
  failed: ['读取失败', 'Read failed', '読み込みに失敗しました'],
  stale: ['刷新失败，仍显示上次结果', 'Refresh failed; previous results remain visible', '更新に失敗しました。前回の結果を表示しています'],
  unavailable: ['此服务尚未提供此操作', 'This operation is not available on this service', 'このサービスではこの操作を利用できません'],
  desktop: ['请在桌面窗口中操作', 'Open the desktop window to make changes', '変更するにはデスクトップ画面を開いてください'],
  unknown: ['未知', 'Unknown', '不明'],
  not_recorded: ['未录得', 'Not recorded', '記録されていません'],
  no_change: ['相同', 'Same', '同じ'],
  changed: ['已变化：{names}', 'Changed: {names}', '変更あり：{names}'],
  new_exact: ['{count} 条新请求', '{count} new requests', '新しいリクエスト {count} 件'],
  new_lower_bound: ['至少 {count} 条新请求', 'At least {count} new requests', '新しいリクエストは {count} 件以上'],
  pending: ['处理中', 'Pending', '処理待ち'],
  ok: ['完成', 'Complete', '完了'],
  upstream_error: ['上游错误', 'Upstream error', '上流エラー'],
  network_error: ['网络错误', 'Network error', 'ネットワークエラー'],
  starred: ['已星标', 'Starred', 'スター付き'],
  unstarred: ['未星标', 'Not starred', 'スターなし'],
  copy_full: ['复制完整部分', 'Copy full part', '全体をコピー'],
  copy_loaded: ['复制已加载内容', 'Copy loaded content', '読み込み済みの内容をコピー'],
  incomplete_copy: ['内容尚未完整加载', 'The content is not fully loaded', '内容の読み込みが完了していません'],
  load_more: ['继续读取', 'Load more', '続きを読み込む'],
  save: ['保存', 'Save', '保存'],
  saving: ['保存中…', 'Saving…', '保存中…'],
  saved: ['已保存', 'Saved', '保存しました'],
  dirty: ['有未保存修改', 'Unsaved changes', '未保存の変更があります'],
  conflict: ['配置已变化，请核对后重新提交', 'Settings changed; review before submitting again', '設定が変更されました。確認して再送信してください'],
  outcome_unknown: ['请求已发出，结果尚未确认', 'The request was sent; its outcome is not confirmed', '送信済みですが、結果は確認できていません'],
  close: ['关闭', 'Close', '閉じる'],
  stay: ['继续编辑', 'Keep editing', '編集を続ける'],
  discard: ['丢弃草稿', 'Discard draft', '下書きを破棄'],
  queue: ['任务', 'Jobs', 'タスク'],
  queued: ['排队中', 'Queued', '待機中'],
  running: ['执行中', 'Running', '実行中'],
  cancelling: ['正在等待安全停止点', 'Waiting for a safe stopping point', '安全に停止できる地点を待っています'],
  succeeded: ['已完成', 'Succeeded', '完了'],
  job_failed: ['执行失败', 'Failed', '失敗'],
  cancelled: ['已取消', 'Cancelled', 'キャンセル済み'],
  interrupted: ['已中断', 'Interrupted', '中断'],
  cancel_job: ['停止任务', 'Stop job', 'タスクを停止'],
  retry_job: ['核对后重试', 'Review and retry', '確認して再試行'],
  not_cancellable: ['当前阶段无法取消', 'This phase cannot be cancelled', 'この段階ではキャンセルできません'],
  job_detached: ['离开页面后任务继续执行', 'The job continues after leaving this page', 'このページを離れてもタスクは続行します'],
  preview_expired: ['预览已过期，请重新预览', 'Preview expired; create a new preview', 'プレビューの期限が切れました。再度作成してください'],
  delete_confirm: ['删除已预览的 {count} 项', 'Delete the {count} previewed items', 'プレビュー済みの {count} 件を削除'],
  return_origin: ['返回原位置', 'Return to the previous position', '元の位置に戻る'],
  unsaved_title: ['离开前处理未保存修改', 'Resolve unsaved changes before leaving', '離れる前に未保存の変更を処理してください'],
  count_unknown: ['总量未知', 'Total unknown', '総数不明'],
};
export const languages = Object.freeze(['zh', 'en', 'ja']);
export const messageKeys = Object.freeze(Object.keys(rows));
export function translate(key, language = 'zh', params = {}) {
  const index = languages.indexOf(language);
  if (index < 0 || !Object.hasOwn(rows, key)) throw new TypeError('Unknown interface language or message key');
  return rows[key][index].replace(/\{([a-z_]+)\}/g, (_, name) => {
    if (!Object.hasOwn(params, name) || !['string', 'number'].includes(typeof params[name])) throw new TypeError('Missing message parameter');
    return String(params[name]);
  });
}
export function vocabularyLabel(vocabulary, key, language) {
  return vocabulary?.terms.find(term => term.key === key)?.labels?.[language] || key;
}
