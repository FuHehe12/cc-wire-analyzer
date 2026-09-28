# feature_ids: APP-05, NFR-07, NFR-08
"""A read-only document shell; all dynamic strings are escaped text."""
from dataclasses import dataclass
from html import escape
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, unquote

from ccwa.core.errors import ERROR_CATALOG, ACTION_LABELS

WORDS = {
    "browser": ("接口浏览", "API browser", "API ブラウザー"),
    "readonly": ("只读 · 本机数据", "Read only · local data", "読み取り専用 · ローカルデータ"),
    "directory": ("接口目录", "Operations", "操作一覧"),
    "json": ("原始 JSON", "Original JSON", "元の JSON"),
    "data": ("查询结果", "Query result", "検索結果"),
    "coverage": ("覆盖与缺口", "Coverage and gaps", "範囲と欠落"),
    "context": ("快照与范围", "Snapshot and scope", "スナップショットと範囲"),
    "next": ("继续读取", "Continue reading", "続きを読む"),
    "more": ("还有未交付内容，请继续读取", "More content remains; continue reading", "未表示の内容があります。続きを読み込んでください"),
    "null": ("未提供", "Not supplied", "未提供"),
    "empty": ("空集合", "Empty collection", "空の集合"),
    "value": ("值", "Value", "値"),
    "details": ("展开完整内容", "Show full content", "全文を表示"),
    "error": ("读取失败", "Read failed", "読み取り失敗"),
    "error_message": ("错误说明", "Error explanation", "エラーの説明"),
    "action": ("后续建议", "Suggested next step", "次の手順"),
    "large": ("内容超出浏览页安全上限", "Content exceeds the browser safety limit", "表示内容が安全上限を超えています"),
    "large_note": ("本页没有省略后冒充完整结果。请打开原始 JSON，并按其中的续页入口读取。", "No partial view is presented as complete. Open the original JSON and follow its continuation links.", "部分的な内容を完全な結果として表示しません。元の JSON と続きのリンクをご利用ください。"),
    "bytes": ("UTF-8 字节", "UTF-8 bytes", "UTF-8 バイト"),
    "limit": ("浏览上限", "Display limit", "表示上限"),
    "language": ("语言", "Language", "言語"),
    "theme": ("外观", "Appearance", "外観"),
    "system": ("跟随系统", "System", "システム"),
    "light": ("浅色", "Light", "ライト"),
    "dark": ("深色", "Dark", "ダーク"),
    "local_example": ("本机真实对象样例", "Observed local object", "確認済みローカル対象"),
    "read_example": ("读取当前数据", "Read current data", "現在のデータを読む"),
    "reference": ("参考写法 · 当前未取得适用样本", "Reference syntax · no suitable sample available", "参考書式 · 適切なサンプルなし"),
    "restricted": ("需要桌面权限", "Desktop permission required", "デスクトップ権限が必要"),
    "mutation": ("操作接口 · 仅列说明", "Mutation · documentation only", "更新操作 · 説明のみ"),
    "parameters": ("参数", "Parameters", "パラメーター"),
    "find": ("查找接口", "Find an operation", "操作を検索"),
    "schema": ("完整 Schema", "Complete schema", "完全なスキーマ"),
    "sample_note": ("样例来自本次有限取样；对象可能随后被删除或快照过期。未取到样本不表示本机没有数据。", "Examples use bounded sampling from this request. Objects may later disappear or snapshots expire. Missing samples do not prove an empty local store.", "今回の限定的な取得結果から例を作成します。対象の削除や期限切れがあり得ます。例がないことはデータがない証明ではありません。"),
}


def language(header):
    for item in str(header or "").split(","):
        code = item.split(";", 1)[0].strip().lower().split("-", 1)[0]
        if code in {"zh", "en", "ja"}:
            return code
    return "zh"


def word(key, lang="zh"):
    return WORDS[key][("zh", "en", "ja").index(lang)]


def label(key, lang="zh", tag="span"):
    return f'<{tag} data-i18n="{key}">{escape(word(key, lang))}</{tag}>'


@dataclass(frozen=True)
class HtmlContext:
    title: str = "CC Wire Analyzer"
    summary: str = ""
    lang: str = "zh"
    json_url: str | None = None
    # App injects Registry-backed GET/audience validation. Query never imports app.
    allowed_link: Callable[[str], bool] | None = None


def safe_link(value, context, *, html=True):
    if not isinstance(value, str) or len(value) > 32768 or any(ord(c) < 32 for c in value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    decoded = unquote(parsed.path)
    if (parsed.scheme or parsed.netloc or parsed.fragment or not parsed.path.startswith("/api/")
            or "\\" in decoded or ".." in decoded.split("/") or decoded.startswith("//")):
        return None
    if context.allowed_link is None or not context.allowed_link(decoded):
        return None
    params = [(key, val) for key, val in parse_qsl(parsed.query, keep_blank_values=True) if key != "format"]
    # Raw streaming bytes are never consumed by an HTML renderer.
    if html and not decoded.endswith("/raw"):
        params.append(("format", "html"))
    return parsed.path+("?"+urlencode(params) if params else "")


def anchor(url, text, context, *, html=True):
    target = safe_link(url, context, html=html)
    return f'<a href="{escape(target, quote=True)}">{text}</a>' if target else text


def shell(body, context):
    lang = context.lang if context.lang in {"zh", "en", "ja"} else "zh"
    original = anchor(context.json_url, label("json", lang), context, html=False) if context.json_url else ""
    title = label("browser", lang) if context.title == word("browser", lang) else escape(context.title)
    return ('<!doctype html><html lang="'+lang+'"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="referrer" content="no-referrer"><title>'+escape(context.title)+' · CCWA</title>'
        '<link rel="stylesheet" href="/static/v05/styles/tokens.css">'
        '<link rel="stylesheet" href="/view/assets/browser.css">'
        '<script src="/view/assets/browser.js" defer></script></head><body>'
        '<header class="top"><a class="brand" href="/view">CC Wire Analyzer</a>'
        +label("browser", lang)+'<span class="readonly">'+label("readonly", lang)+'</span>'
        '<div class="preferences"><label>'+label("language", lang)
        +'<select id="language" aria-label="Language"><option value="zh">中文</option><option value="en">English</option><option value="ja">日本語</option></select></label>'
        '<label>'+label("theme", lang)+'<select id="theme" aria-label="Appearance">'
        +''.join('<option value="'+key+'" data-i18n="'+key+'">'+word(key, lang)+'</option>' for key in ("system", "light", "dark"))
        +'</select></label></div></header><main><nav><a href="/view">'+label("directory", lang)+'</a>'+original+'</nav>'
        '<h1>'+title+'</h1><p class="summary">'+escape(context.summary)+'</p>'+body+'</main></body></html>')


def error_heading(data, context):
    error = data.get("error", {})
    definition = ERROR_CATALOG.get(error.get("code"))
    messages = {lang: getattr(definition, lang) if definition else word("error", lang) for lang in ("zh", "en", "ja")}
    attributes = " ".join('data-'+lang+'="'+escape(message, quote=True)+'"' for lang, message in messages.items())
    action = error.get("action", {}).get("kind", "none")
    labels = ACTION_LABELS.get(action, ACTION_LABELS["none"])
    actions = " ".join('data-'+lang+'="'+escape(text, quote=True)+'"' for lang, text in zip(("zh", "en", "ja"), labels))
    return '<section class="error"><h2>'+label("error", context.lang)+'</h2><p data-localized '+attributes+'>'+escape(messages[context.lang])+'</p><p>'+label("action", context.lang)+': <span data-localized '+actions+'>'+escape(labels[("zh", "en", "ja").index(context.lang)])+'</span></p></section>'
