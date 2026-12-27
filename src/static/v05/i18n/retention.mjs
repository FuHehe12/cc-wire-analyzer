// feature_ids: APP-02, REC-06, NFR-08
export const retentionRows={
  fault_delete_not_started:['文件被占用，本次没有删除录制。解除占用后请重新预览。','Files are in use. No recordings were deleted. Preview again after the files are released.','ファイルが使用中のため、録画データは削除されませんでした。使用を終了してから再度プレビューしてください。'],
  fault_delete_pending_recovery:['文件被占用，删除尚未完成。解除占用后重启应用，继续完成已确认的删除。','Files are in use. Release them and restart the app to finish the confirmed deletion.','ファイルが使用中で削除が完了していません。使用を終了し、アプリを再起動すると確認済みの削除を続行します。'],
  fault_delete_preview_changed:['星标、备注或录制范围已变，请重新预览。','Stars, notes or selected recordings changed. Preview again.','スター、メモまたは対象範囲が変わりました。再度プレビューしてください。'],
  affected_stars:['受影响的星标','Affected stars','影響を受けるスター'],
  affected_step_notes:['请求备注','Request notes','リクエストのメモ'],
  affected_thread_notes:['会话备注','Session notes','セッションのメモ'],
  affected_unknown:['暂无法统计','Count unavailable','集計できません'],
  cache_days_help:['缓存天数为0时关闭自动瘦身；瘦身只回收可重建缓存，原始录制仍按保留策略处理。','0 cache days disables automatic thinning. Thinning removes rebuildable caches only; raw captures follow the retention policy.','キャッシュ日数が0なら自動縮小を無効にします。縮小は再構築可能なキャッシュのみが対象で、元の記録は保存ポリシーに従います。'],
  retention_policy:['数据保留','Data retention','データの保存期間'],raw_retention_days:['本机原始录制保留天数','Local raw capture retention days','ローカル記録の保存日数'],cache_days:['派生缓存瘦身天数','Derived cache thinning days','派生キャッシュの縮小日数'],retention_help:['0 表示永久保留。缩短保留期会先预览已受影响的本机日期；导入来源不自动删除。保存后后台任务按日执行清理。','0 keeps raw captures permanently. A shorter period previews affected local dates first; imported sources are never automatically deleted. Saved policy is applied by background cleanup jobs, one day at a time.','0 は元の記録を永久保存します。期間を短縮すると対象のローカル日付を先に確認します。インポート元は自動削除しません。保存後はバックグラウンドで日単位に整理します。'],retention_preview:['缩短保留期预览','Shorter retention preview','保存期間短縮の確認'],retention_affected:['将受影响的采集日期数','Affected capture dates','対象となる収集日数'],retention_delete_notice:['确认后保存新保留策略，所列过期本机原始录制将由后台清理，无法撤销。','Confirming saves the policy. Listed expired local raw captures will be cleaned up in the background and cannot be recovered.','確認するとポリシーを保存し、表示した期限切れローカル記録をバックグラウンドで削除します。取り消せません。'],retention_confirm:['保存此保留策略','Save this retention policy','この保存ポリシーを保存'],retention_rebase:['重新读取设置版本（保留草稿）','Reload settings version (keep draft)','設定バージョンを再読込（下書き保持）'],retention_expired:['预览过期或设置/目录已变化时，须重新预览。','Preview again if it expires or settings/catalog change.','期限切れや設定・目録の変更後は再確認してください。'],
};
