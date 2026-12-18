# feature_ids: APP-04, NFR-07, NFR-08
"""One error catalog for HTTP, command line, generated help and UI resources."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from types import MappingProxyType
from typing import Any, Mapping


@dataclass(frozen=True)
class ErrorDefinition:
    code: str
    http_status: int
    action: str
    zh: str
    en: str
    ja: str

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "http_status": self.http_status,
                "action": self.action,
                "messages": {"zh": self.zh, "en": self.en, "ja": self.ja}}


_DEFINITIONS = (
    ErrorDefinition("bad_parameter", 400, "none", "参数不合法。", "Invalid parameter.", "パラメーターが無効です。"),
    ErrorDefinition("cursor_mismatch", 400, "restart_query", "续页条件与原查询不同。", "Cursor does not match the query.", "カーソルと検索条件が一致しません。"),
    ErrorDefinition("capability_required", 403, "none", "需要桌面控制权限。", "Desktop control permission is required.", "デスクトップの操作権限が必要です。"),
    ErrorDefinition("origin_denied", 403, "none", "请求来源未获允许。", "Request origin is not allowed.", "リクエスト元が許可されていません。"),
    ErrorDefinition("not_found", 404, "none", "对象不存在。", "Object not found.", "対象が見つかりません。"),
    ErrorDefinition("unknown_operation", 404, "none", "此版本未提供该操作。", "This operation is not available in this version.", "このバージョンには指定の操作がありません。"),
    ErrorDefinition("cursor_expired", 409, "restart_query", "查询已过期，请刷新。", "Query expired; refresh to continue.", "検索の有効期限が切れました。更新してください。"),
    ErrorDefinition("revision_conflict", 409, "refresh_state", "状态已经变化，请重新核对。", "State changed; review the current version.", "状態が変更されました。現在の内容を確認してください。"),
    ErrorDefinition("idempotency_conflict", 409, "none", "同一幂等键的输入不同。", "The idempotency key was used with different input.", "同じ冪等キーに異なる入力が指定されました。"),
    ErrorDefinition("busy", 409, "retry_later", "相关资源正在使用。", "The resource is busy.", "リソースは使用中です。"),
    ErrorDefinition("recording_active", 409, "refresh_state", "请先停止录制。", "Stop recording before this operation.", "先に記録を停止してください。"),
    ErrorDefinition("recording_owned", 409, "refresh_state", "线路由另一个录制会话使用。", "Another recording session owns this line.", "別の記録セッションがこの接続を使用しています。"),
    ErrorDefinition("recording_scope_conflict", 409, "refresh_state", "录制线路集合重叠。", "Recording line selections overlap.", "記録する接続の範囲が重複しています。"),
    ErrorDefinition("capability_unavailable", 409, "none", "此能力尚未启用。", "This capability is not enabled.", "この機能は有効になっていません。"),
    ErrorDefinition("raw_range_missing", 409, "adjust_range", "请求范围中有未录到的字节。", "The requested range contains uncaptured bytes.", "指定範囲に未記録のバイトがあります。"),
    ErrorDefinition("integrity_failed", 409, "open_storage", "数据校验失败。", "Data integrity verification failed.", "データの整合性検証に失敗しました。"),
    ErrorDefinition("day_busy", 409, "retry_later", "该日期仍有读写占用。", "The day is in use by readers or writers.", "指定日のデータは読み取りまたは書き込み中です。"),
    ErrorDefinition("file_in_use", 409, "retry_later", "文件正在被占用。", "The file is in use.", "ファイルは使用中です。"),
    ErrorDefinition("already_imported", 409, "open_storage", "这些内容已经导入。", "This content has already been imported.", "この内容は既にインポートされています。"),
    ErrorDefinition("source_day_conflict", 409, "open_storage", "同一来源日期已有不同内容。", "The source day already contains different content.", "同じソースと日付に異なる内容が存在します。"),
    ErrorDefinition("config_changed", 409, "refresh_state", "客户端配置已经变化。", "Client configuration changed.", "クライアント設定が変更されました。"),
    ErrorDefinition("client_config_invalid", 409, "open_client_setup", "客户端配置无法使用。", "Client configuration is invalid.", "クライアント設定が無効です。"),
    ErrorDefinition("client_version_unverified", 409, "open_client_setup", "客户端版本尚未核验。", "The client version has not been verified.", "クライアントのバージョンは未検証です。"),
    ErrorDefinition("takeover_conflict", 409, "open_client_setup", "已有其他实例接管配置。", "Another instance has taken over the configuration.", "別のインスタンスが設定を引き継いでいます。"),
    ErrorDefinition("self_target", 409, "open_client_setup", "上游不能指向 CCWA 自身。", "The upstream must not point to CCWA itself.", "上流を CCWA 自身に設定することはできません。"),
    ErrorDefinition("outcome_unknown", 409, "review_outcome", "外部操作结果未确定，请先核对。", "The external outcome is unknown; review before retrying.", "外部操作の結果が不明です。再試行前に確認してください。"),
    ErrorDefinition("input_too_large", 413, "split_input", "输入超过大小上限。", "Input exceeds the size limit.", "入力がサイズ制限を超えています。"),
    ErrorDefinition("range_invalid", 416, "adjust_range", "读取范围不合法。", "The requested range is invalid.", "指定された読み取り範囲が無効です。"),
    ErrorDefinition("job_limit", 429, "retry_later", "后台任务已达上限。", "The background job limit has been reached.", "バックグラウンド処理数が上限に達しました。"),
    ErrorDefinition("internal", 500, "none", "程序内部错误，请提供请求编号。", "Internal error; report the request identifier.", "内部エラーです。リクエスト識別子をお知らせください。"),
    ErrorDefinition("output_truncated", 502, "inspect_job", "模型输出未完成。", "Model output is incomplete.", "モデルの出力が完了していません。"),
    ErrorDefinition("upstream_unavailable", 502, "inspect_job", "模型服务暂不可用。", "The model service is unavailable.", "モデルサービスを利用できません。"),
    ErrorDefinition("source_unavailable", 503, "open_storage", "录制来源暂不可读。", "The recording source is unavailable.", "記録ソースを読み取れません。"),
    ErrorDefinition("storage_unavailable", 503, "open_storage", "存储暂不可用。", "Storage is unavailable.", "ストレージを利用できません。"),
)
ERROR_CATALOG: Mapping[str, ErrorDefinition] = MappingProxyType({d.code: d for d in _DEFINITIONS})
ACTION_PARAMETERS: Mapping[str, frozenset[str]] = MappingProxyType({
    "none": frozenset(), "restart_query": frozenset(), "refresh_state": frozenset(),
    "retry_later": frozenset({"retry_after_ms"}),
    "open_settings": frozenset({"panel"}),
    "open_client_setup": frozenset({"client", "panel"}),
    "open_storage": frozenset({"source_id", "day", "panel"}),
    "inspect_job": frozenset({"job_id"}),
    "split_input": frozenset({"field", "maximum"}),
    "adjust_range": frozenset({"field", "available_ranges", "maximum"}),
    "review_outcome": frozenset({"job_id", "object_ref"}),
})
ACTION_LABELS: Mapping[str, tuple[str, str, str]] = MappingProxyType({
    "none": ("无后续动作", "No action", "操作なし"),
    "restart_query": ("重新查询", "Restart query", "再検索"),
    "refresh_state": ("刷新状态", "Refresh state", "状態を更新"),
    "retry_later": ("稍后重试", "Retry later", "後で再試行"),
    "open_settings": ("打开设置", "Open settings", "設定を開く"),
    "open_client_setup": ("检查客户端接入", "Review client setup", "クライアント設定を確認"),
    "open_storage": ("查看存储", "Inspect storage", "ストレージを確認"),
    "inspect_job": ("查看任务", "Inspect job", "処理を確認"),
    "split_input": ("分段输入", "Split input", "入力を分割"),
    "adjust_range": ("调整读取范围", "Adjust range", "読み取り範囲を変更"),
    "review_outcome": ("核对操作结果", "Review outcome", "操作結果を確認"),
})


def _json_copy(value: Any) -> Any:
    """Accept JSON values only, without ever invoking user objects or __dict__."""
    if type(value) is str:
        # Python's per-scalar loop dominated persisted query pages at scale.
        # The C regex engine makes the same check without allocating UTF-8.
        if not value.isascii() and re.search(r"[\ud800-\udfff]", value):
            raise TypeError("JSON strings must contain valid Unicode scalars")
        return value
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_copy(item) for item in value]
    if type(value) is dict or isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            if type(key) is not str:
                raise TypeError("Expected a finite JSON value")
            if not key.isascii():
                _json_copy(key)
            result[key] = _json_copy(item)
        return result
    raise TypeError("Expected a finite JSON value")


def _freeze_containers(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_containers(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_containers(item) for item in value)
    return value


@dataclass(frozen=True)
class ErrorAction:
    kind: str = "none"
    params: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in ACTION_PARAMETERS:
            raise ValueError("Unknown error action")
        if set(self.params) - ACTION_PARAMETERS[self.kind]:
            raise ValueError("Unsupported error action parameter")
        copied = _json_copy(self.params)
        if "retry_after_ms" in copied:
            value = copied["retry_after_ms"]
            if type(value) is not int or value < 0:
                raise ValueError("retry_after_ms must be non-negative")
        # These are identifiers, never commands, paths or navigation URLs.
        for name in ("panel", "client", "source_id", "day", "job_id", "field"):
            value = copied.get(name)
            if name in copied and (not isinstance(value, str) or len(value) > 256
                                      or re.fullmatch(r"[A-Za-z0-9_.-]+", value) is None):
                raise ValueError("Invalid action identifier")
        if "maximum" in copied and (type(copied["maximum"]) is not int or copied["maximum"] < 0):
            raise ValueError("maximum must be non-negative")
        if "available_ranges" in copied:
            ranges = copied["available_ranges"]
            if not isinstance(ranges, list) or any(
                not isinstance(item, list) or len(item) != 2
                or any(type(v) is not int or v < 0 for v in item) or item[1] < item[0]
                for item in ranges
            ):
                raise ValueError("Invalid available ranges")
        if "object_ref" in copied:
            ref = copied["object_ref"]
            if not isinstance(ref, dict) or set(ref) != {"type", "id"}:
                raise ValueError("Invalid object reference")
            if ref["type"] not in ("step", "snapshot", "source", "release", "upload", "job"):
                raise ValueError("Invalid object reference type")
            if not isinstance(ref["id"], str) or re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", ref["id"]) is None:
                raise ValueError("Invalid object reference identifier")
        object.__setattr__(self, "params", _freeze_containers(copied))

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "params": _json_copy(self.params)}


class AppError(Exception):
    """Safe public error. Callers must supply only non-sensitive details."""

    def __init__(self, code: str, *, message: str | None = None,
                 details: Mapping[str, Any] | None = None,
                 retryable: bool = False, action: ErrorAction | None = None):
        definition = ERROR_CATALOG.get(code)
        if definition is None:
            raise ValueError("Unregistered public error code")
        if message is not None and not isinstance(message, str):
            raise TypeError("Error message must be text")
        if type(retryable) is not bool or (action is not None and not isinstance(action, ErrorAction)):
            raise TypeError("Invalid error fields")
        self.code = code
        self.http_status = definition.http_status
        self.message = message if message is not None else definition.zh
        self.details = MappingProxyType(_json_copy(details or {}))
        self.retryable = bool(retryable)
        self.action = action or ErrorAction(definition.action)
        super().__init__(self.message)

    def to_dict(self, request_id: str) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message,
                          "details": _json_copy(self.details), "retryable": self.retryable,
                          "action": self.action.to_dict()}, "request_id": request_id}

    @property
    def cli_exit_code(self) -> int:
        if self.http_status in (400, 413, 416):
            return 2
        if self.http_status in (403, 409):
            return 4
        return 1


def bad_parameter(field: str, reason: str) -> AppError:
    return AppError("bad_parameter", details={"field": field, "reason": reason})


def error_catalog() -> list[dict[str, Any]]:
    return [definition.to_dict() for definition in ERROR_CATALOG.values()]


def action_catalog() -> list[dict[str, Any]]:
    return [{"kind": kind, "params": sorted(params),
             "labels": dict(zip(("zh", "en", "ja"), ACTION_LABELS[kind], strict=True))}
            for kind, params in ACTION_PARAMETERS.items()]
