# feature_ids: APP-04, APP-02, NFR-08
"""Business terminology only: recorded text and arbitrary model names never enter it."""
import hashlib
from datetime import datetime, timezone

from ccwa.core.errors import bad_parameter
from ccwa.core.scope import REQUEST_KINDS, STATUS_VALUES
from ccwa.query.cursors import canonical
from ccwa.query.filtering import coverage

ROWS = {
    "request_kind": {
        "main": ("主请求", "Main request", "メインリクエスト"),
        "subagent": ("子代理请求", "Subagent request", "サブエージェントリクエスト"),
        "title": ("生成标题", "Title generation", "タイトル生成"),
        "compact": ("压缩上下文", "Context compaction", "コンテキスト圧縮"),
        "security": ("安全检查", "Security check", "安全性チェック"),
        "count_tokens": ("计数令牌", "Token count", "トークン数の計算"),
        "quota_probe": ("额度探测", "Quota probe", "利用枠の確認"),
        "hook_eval": ("钩子评估", "Hook evaluation", "フック評価"),
        "notify_eval": ("通知评估", "Notification evaluation", "通知評価"),
        "self_prompt": ("自动追问", "Automatic follow-up", "自動フォローアップ"),
        "other": ("其他或未判明", "Other or undetermined", "その他・未判定")},
    "status": {
        "ok": ("传输正常", "Transport completed", "通信完了"),
        "upstream_error": ("上游错误", "Upstream error", "上流エラー"),
        "network_error": ("网络错误", "Network error", "ネットワークエラー"),
        "pending": ("传输中", "In progress", "通信中"),
        "cancelled": ("传输已取消", "Transfer cancelled", "通信をキャンセル"),
        "interrupted": ("传输未完整结束", "Incomplete stream", "通信が未完了"),
        "unknown": ("证据不足", "Insufficient evidence", "証拠不足")},
    "protocol": {
        "messages": ("Messages 协议", "Messages protocol", "Messages プロトコル"),
        "chat": ("Chat Completions 协议", "Chat Completions protocol", "Chat Completions プロトコル"),
        "responses": ("Responses 协议", "Responses protocol", "Responses プロトコル")},
    "role": {"system": ("系统", "System", "システム"), "developer": ("开发者", "Developer", "開発者"),
        "user": ("用户", "User", "ユーザー"), "assistant": ("助手", "Assistant", "アシスタント"),
        "tool": ("工具", "Tool", "ツール"), "unknown": ("未知角色", "Unknown role", "不明な役割")},
    "content_kind": {"text": ("文字", "Text", "テキスト"), "reasoning": ("思考", "Reasoning", "推論"),
        "tool_call": ("工具调用", "Tool call", "ツール呼び出し"), "tool_result": ("工具结果", "Tool result", "ツール結果"),
        "tool_definition": ("工具定义", "Tool definition", "ツール定義"), "parameter": ("参数", "Parameter", "パラメーター"),
        "metadata": ("元信息", "Metadata", "メタデータ"), "media": ("媒体引用", "Media reference", "メディア参照"),
        "other": ("未展示内容", "Unrendered content", "未表示の内容")},
    "metric": {"input": ("输入令牌", "Input tokens", "入力トークン"),
        "input_total": ("总输入令牌", "Total input tokens", "総入力トークン"),
        "output": ("输出令牌", "Output tokens", "出力トークン"),
        "cache_read": ("缓存读取令牌", "Cache-read tokens", "キャッシュ読込トークン"),
        "cache_write": ("缓存写入令牌", "Cache-write tokens", "キャッシュ書込トークン"),
        "reasoning": ("思考令牌", "Reasoning tokens", "推論トークン"),
        "duration": ("耗时", "Duration", "所要時間")},
    "client": {"claude": ("Claude Code", "Claude Code", "Claude Code"),
        "opencode": ("OpenCode", "OpenCode", "OpenCode"), "dsh": ("DSH", "DSH", "DSH")}}


def terms():
    if set(ROWS["request_kind"]) != set(REQUEST_KINDS) or set(ROWS["status"]) != set(STATUS_VALUES):
        raise ValueError("Business enum translations are incomplete")
    return [{"key": group+"."+code, "labels": dict(zip(("zh", "en", "ja"), labels)), "definition_key": None}
            for group, values in sorted(ROWS.items()) for code, labels in sorted(values.items())]


def label_key(field, value):
    group = "request_kind" if field == "kind" else field
    return group+"."+value if value in ROWS.get(group, {}) else None


def read(arguments):
    if set(arguments)-{"version", "format", "_context"}:
        raise bad_parameter("parameters", "unsupported_parameter")
    values = terms()
    version = hashlib.sha256(canonical(values)).hexdigest()
    unchanged = arguments.get("version") == version
    return {"data": {"version": version, "unchanged": unchanged, "terms": [] if unchanged else values},
        "coverage": coverage([]), "truncated": False, "next": {"page": None, "parts": []},
        "as_of": datetime.now(timezone.utc).isoformat(), "snapshot_id": "vocab_"+version}
