// feature_ids: REC-09, TOOL-06, CON-03, NFR-10
export const faultRows={
  client_health_remedy:['处理办法','How to resolve','対処方法'],
  client_login_steps:['打开 Claude Code 完成重新登录，再运行体检。此处只读取到期时间，没有发送凭据。','Sign in again in Claude Code, then run this check again. Only local expiry metadata was read; no credentials were sent.','Claude Code で再ログインし、再度点検してください。有効期限のみを読み取り、認証情報は送信していません。'],
  client_config_steps:['检查客户端配置文件的 JSON 格式、上游地址和文件读取权限，再重新体检。','Check the JSON syntax, upstream address and read permissions of the client configuration, then check again.','クライアント設定の JSON 構文、上流アドレス、読み取り権限を確認し、再度点検してください。'],
  fault_unknown:['操作遇到问题，请查看诊断详情。','The operation encountered a problem. See diagnostic details.','操作で問題が発生しました。診断情報を確認してください。'],
  fault_disk_full:['磁盘空间不足，请释放录制目录所在磁盘的空间。','The recording disk is full. Free disk space.','記録先の空き容量が不足しています。空き容量を確保してください。'],
  fault_permission_denied:['录制目录无法写入，请检查目录权限。','The recording directory is not writable. Check its permissions.','記録先に書き込めません。アクセス権を確認してください。'],
  fault_database_busy:['数据库正被占用，程序会继续尝试写入。','The database is busy. Recording writes will be retried.','データベースが使用中です。書き込みを再試行します。'],
  fault_storage_unavailable:['文件或存储暂不可用，请检查目录与磁盘。','Files or storage are unavailable. Check the directory and disk.','ファイルまたはストレージを利用できません。保存先を確認してください。'],
  fault_self_target:['上游地址指向本工具，无法转发；请检查上游或还原历史配置。','The upstream points to this app. Check the upstream or restore a previous configuration.','上流がこのアプリを指しています。上流設定を確認するか履歴を復元してください。'],
  fault_client_config_invalid:['客户端配置无法读取或内容无效，请检查配置文件。','The client configuration is unreadable or invalid. Check its file.','クライアント設定を読み取れないか、内容が無効です。設定ファイルを確認してください。'],
  fault_config_changed:['客户端配置已被其他程序改动，请重新核对后开始录制。','Another program changed the client configuration. Review it before recording again.','他のプログラムが設定を変更しました。確認してから記録を開始してください。'],
  fault_takeover_conflict:['配置仍有未结束的接管或恢复记录，请先检查配置恢复状态。','A configuration takeover or recovery is still pending. Check its recovery status.','設定の管理または復元処理が残っています。復元状態を確認してください。'],
  fault_upstream_unavailable:['无法连接上游，请检查地址与网络。','The upstream is unavailable. Check its address and network.','上流に接続できません。アドレスとネットワークを確認してください。'],
  fault_loopback_upstream:['上游经过另一台本机服务；该服务必须保持运行，请确认它没有转回本工具。','The upstream uses another local service. Keep it running and ensure it does not route back here.','上流は別のローカルサービスです。稼働を維持し、このアプリに転送が戻らないことを確認してください。'],
  fault_dead_local_port:['上游指向未监听的本机端口；请启动对应网关或还原上游配置。','No service listens on the local upstream port. Start the gateway or restore the upstream configuration.','ローカル上流ポートが待ち受けていません。ゲートウェイを起動するか設定を復元してください。'],
  fault_login_expired:['已保存的订阅登录已过期，请在客户端重新登录。','Saved subscription credentials have expired. Sign in again in the client.','保存されたサブスクリプション認証は期限切れです。クライアントで再ログインしてください。'],
  restore_external_change:['配置被外部修改，录制已停止；保留外部修改，请在接入页面检查上游。','External configuration changes stopped recording. Those changes were preserved; review the upstream in Connections.','外部の設定変更により記録を停止しました。変更は保持されています。接続画面で上流を確認してください。'],
  restore_retry_required:['配置尚未恢复，程序会重试；请保持服务运行并检查配置文件权限。','Configuration recovery is pending and will be retried. Keep the service running and check file permissions.','設定はまだ復元されていません。再試行するためサービスを維持し、ファイル権限を確認してください。'],
  client_start_failed:['客户端接入或自动录制未成功','Client connection or automatic recording failed','クライアント接続または自動記録が失敗しました'],
  inspect_connection:['检查接入配置','Review connections','接続設定を確認'],
};
export function faultText(code,t){try{return t(`fault_${code}`);}catch{return t('fault_unknown');}}
