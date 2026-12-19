// feature_ids: SEQ-02, SEQ-03, NFR-08
export const evidenceRows={
  evidence_parent_session:['父子会话','Parent and child sessions','親子セッション'],
  evidence_parent_executor:['父子执行者','Parent and child executors','親子の実行主体'],
  evidence_trigger:['触发关系','Trigger','起動関係'],
  evidence_context:['上下文衔接','Context continuation','コンテキストの継続'],
  legacy_reconstructed:['旧版重建','Rebuilt from legacy capture','旧版の記録から再構築'],reconstructed:['重建数据','Reconstructed capture','再構築された記録'],
  legacy_http_missing:['原始 HTTP 字节和到达时序未保存','Original HTTP bytes and arrival timing were not recorded','元の HTTP バイト列と到着タイミングは保存されていません'],
  reconstructed_no_raw:['此记录没有原始 HTTP 字节可下载；仍可阅读、复制已重建的结构化正文。','No original HTTP bytes are available to download. Reconstructed structured text can still be read and copied.','元の HTTP バイト列はダウンロードできません。再構築された構造化本文は閲覧・コピーできます。'],
  coverage_scan_pending:['范围尚未扫描完','Scope scan is not finished','範囲の走査が未完了'],coverage_derived_pending:['解析仍在处理中','Parsing is still in progress','解析処理中'],coverage_derived_unavailable:['部分解析数据不可用','Some parsed data is unavailable','一部の解析データが利用できません'],coverage_partial_evidence:['部分记录证据不完整','Some records have incomplete evidence','一部の記録は根拠が不完全です'],coverage_filter_unknown:['部分记录的筛选字段未确定','Some filter fields are not determined','一部の絞り込み項目は未確定です'],coverage_scope_not_computed:['部分范围归属尚未计算','Some scope membership is not computed','一部の範囲への所属が未計算です'],coverage_raw_integrity_or_gap:['原始记录有完整性问题或缺段','Raw records have integrity issues or gaps','元の記録に整合性問題または欠落があります'],
  coverage_predecessor_unresolved:['前驱请求未确定','Predecessor request unresolved','先行リクエストは未確定'],coverage_context_break:['上下文不连续','Context break','コンテキストが連続していません'],coverage_initial_input:['轮次起始输入','Initial turn input','ターンの最初の入力'],coverage_content_unavailable:['内容不可读','Content unavailable','内容を読み取れません'],coverage_tool_result_continuation:['按工具结果续接','Continued by tool results','ツール結果による継続'],
  evidence_human:['用户输入（按默认规则）','User input (default classification)','ユーザー入力（既定の分類）'],evidence_machine:['客户端自动输入','Client-generated input','クライアントの自動入力'],
  evidence_unknown:['未知','Unknown','不明'],turn_end_unknown:['结束状态未知','End state unknown','終了状態は不明'],record_ref:['记录引用','Record reference','記録の参照'],
  evidence_ok:['响应完成','Response complete','レスポンス完了'],evidence_upstream_error:['上游错误','Upstream error','上流エラー'],evidence_network_error:['网络错误','Network error','通信エラー'],evidence_pending:['等待响应','Response pending','応答待ち'],
  evidence_actor_unknown:['执行者身份未知','Actor identity unknown','実行者は不明'],evidence_reported_actor:['已报告执行者','Reported actor','報告された実行者'],evidence_unresolved:['关联未确定','Unresolved association','関連は未確定'],
  evidence_main:['主对话','Main conversation','主会話'],evidence_subagent:['子代理','Subagent','サブエージェント'],evidence_title:['标题生成','Title generation','タイトル生成'],evidence_compact:['上下文压缩','Context compaction','コンテキスト圧縮'],evidence_security:['安全检查','Security check','セキュリティ確認'],evidence_count_tokens:['令牌计数','Token count','トークン数の計測'],evidence_quota_probe:['额度探测','Quota probe','使用枠の確認'],evidence_hook_eval:['钩子评估','Hook evaluation','フックの評価'],evidence_notify_eval:['通知评估','Notification evaluation','通知の評価'],evidence_self_prompt:['自动提示','Automatic prompt','自動プロンプト'],evidence_other:['未分类请求','Unclassified request','未分類のリクエスト'],
  evidence_chronological:['时间先后','Chronological order','時刻順'],evidence_accepted:['证据支持','Supported by evidence','根拠あり'],evidence_candidate:['候选关联','Candidate association','関連の候補'],evidence_conflict:['证据冲突','Conflicting evidence','根拠が矛盾'],evidence_reported:['协议报告','Reported by protocol','プロトコルによる報告'],evidence_inferred:['依据推断','Inferred from evidence','根拠に基づく推定'],
};
export function semanticLabel(value,t){if(['cancelled','interrupted'].includes(value))return t(value);try{return t(`evidence_${value}`);}catch{return `${t('evidence_unknown')} (${String(value||'—')})`;}}
export function coverageReasons(reasons,t){return reasons.map(reason=>{try{return t(`coverage_${reason}`);}catch{return reason;}}).join(' · ');}
