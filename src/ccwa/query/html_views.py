# feature_ids: APP-05, NFR-08
"""Present the exact serialized DTO once; no queries or Markdown execution."""
from html import escape

from ccwa.core.schema import dumps
from ccwa.query.html_shell import HtmlContext, anchor, error_heading, label, shell

MAX_INPUT_BYTES = 1024*1024
MAX_HTML_BYTES = 4*1024*1024
MAX_NODES = 20000
LINK_FIELDS = {"read_link", "raw_link", "details_link", "correlations_link", "input_link"}


class LimitReached(Exception):
    pass


class View:
    def __init__(self, context):
        self.context, self.nodes = context, 0

    def value(self, value, key="", depth=0):
        self.nodes += 1
        if self.nodes > MAX_NODES or depth > 40:
            raise LimitReached()
        if value is None:
            return '<span class="missing">'+label("null", self.context.lang)+'</span>'
        if isinstance(value, str):
            text = escape(value)
            if key in LINK_FIELDS:
                return anchor(value, text, self.context)
            if len(value) > 160 or "\n" in value:
                opened = " open" if key in {"text", "a_text", "b_text"} else ""
                return '<details'+opened+' class="text"><summary>'+label("details", self.context.lang)+f' · {len(value):,}</summary><pre>{text}</pre></details>'
            return '<span class="text-value">'+text+'</span>'
        if isinstance(value, dict):
            if not value:
                return "{}"
            if key in {"section_links", "raw_links"}:
                return '<nav>'+''.join(anchor(url, escape(side), self.context) if url else escape(side)+": —" for side, url in value.items())+'</nav>'
            return '<dl>'+''.join('<div><dt>'+escape(str(name))+'</dt><dd>'+self.value(item, name, depth+1)+'</dd></div>' for name, item in value.items())+'</dl>'
        if isinstance(value, list):
            if not value:
                return '<span class="missing">'+label("empty", self.context.lang)+'</span>'
            if all(isinstance(item, dict) for item in value):
                columns = list(dict.fromkeys(name for item in value for name in item))
                return '<div class="table-scroll" tabindex="0"><table><thead><tr>'+''.join('<th scope="col">'+escape(name)+'</th>' for name in columns)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+self.value(item.get(name), name, depth+1)+'</td>' for name in columns)+'</tr>' for item in value)+'</tbody></table></div>'
            return '<ol>'+''.join('<li>'+self.value(item, key, depth+1)+'</li>' for item in value)+'</ol>'
        return '<code>'+escape(dumps(value))+'</code>'


def continuation(data, context):
    value = data.get("next", {})
    links = []
    if value.get("page"):
        links.append(anchor(value["page"], label("next", context.lang), context))
    for index, part in enumerate(value.get("parts", ())):
        links.append(anchor(part, label("details", context.lang)+f" {index+1}", context))
    return '<nav class="continue">'+''.join(links)+'</nav>' if links else ""


def too_large(byte_count, context, *, maximum=MAX_INPUT_BYTES, reason="input_bytes"):
    return shell('<section class="error"><h2>'+label("large", context.lang)+'</h2><p>'+escape(reason)+': '+label("bytes", context.lang)+f': {byte_count:,}; '+label("limit", context.lang)+f': {maximum:,}</p><p>'+label("large_note", context.lang)+'</p></section>', context)


def document(data, context=None):
    context = context or HtmlContext()
    plain = dumps(data, pretty=True)
    byte_count = len(dumps(data).encode("utf-8"))
    if byte_count > MAX_INPUT_BYTES:
        return too_large(byte_count, context)
    view = View(context)
    try:
        if isinstance(data, dict) and "error" in data:
            body = error_heading(data, context)+view.value(data)
        elif isinstance(data, dict) and {"data", "coverage", "next", "snapshot_id"} <= data.keys():
            body = '<section class="meta"><h2>'+label("context", context.lang)+'</h2>'+view.value({key: value for key, value in data.items() if key not in {"data", "coverage", "next"}})+'</section>'
            if data.get("truncated"):
                body += '<p class="notice">'+label("more", context.lang)+'</p>'
            body += continuation(data, context)+'<section><h2>'+label("data", context.lang)+'</h2>'+view.value(data["data"])+'</section>'
            body += '<section class="meta"><h2>'+label("coverage", context.lang)+'</h2>'+view.value(data["coverage"])+'</section>'+continuation(data, context)
        else:
            body = '<section>'+view.value(data)+'</section>'
        body += '<details class="raw"><summary>'+label("json", context.lang)+'</summary><pre data-json>'+escape(plain)+'</pre></details>'
        result = shell(body, context)
    except LimitReached:
        return too_large(byte_count, context, reason=f"structure_limit: nodes={MAX_NODES}, depth=40; input_bytes")
    actual = len(result.encode("utf-8"))
    return result if actual <= MAX_HTML_BYTES else too_large(actual, context, maximum=MAX_HTML_BYTES, reason="rendered_bytes")
