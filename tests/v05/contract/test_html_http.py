"""Actual serve HTML uses the same frozen DTO, shared authorization and raw bytes."""
import json
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

from test_capture_http import line, start
from test_query_http import eventually


class Page(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.links, self.json_text, self.scripts = [], [], []
        self.capturing = False
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self.links.append(attrs["href"])
        if tag == "pre" and "data-json" in attrs:
            self.capturing = True
        if tag == "script":
            self.scripts.append(attrs)
        assert not any(key.startswith("on") for key in attrs)

    def handle_endtag(self, tag):
        if tag == "pre":
            self.capturing = False

    def handle_data(self, value):
        if self.capturing:
            self.json_text.append(value)

    def dto(self):
        return json.loads("".join(self.json_text))


def html_url(url):
    value = urlsplit(url)
    return value.path+"?"+urlencode([(k, v) for k, v in parse_qsl(value.query) if k != "format"]+[("format", "html")])


def test_html_directory_empty_reference_assets_and_public_errors(server):
    guide = server.request("GET", "/api/ai-guide").json()["data"]
    response = server.request("GET", "/view")
    assert response.status_code == 200, response.text
    assert "text/html" in response.headers["content-type"]
    assert "参考写法" in response.text and "当前未取得适用样本" in response.text
    assert all(item["operation_id"] in response.text for item in guide["operations"])
    page = Page(response.text)
    assert not any("/api/ui/" in target or "/internal/" in target for target in page.links)
    assert not any("{id}" in target for target in page.links)
    for route, expected in (("/view/assets/browser.css", "text/css"), ("/view/assets/browser.js", "text/javascript")):
        asset = server.request("GET", route)
        assert asset.status_code == 200 and expected in asset.headers["content-type"]
    error = server.request("GET", "/api/steps?limit=0&format=html", headers={"Accept-Language": "ja"})
    assert error.status_code == 400 and 'lang="ja"' in error.text
    assert Page(error.text).dto()["error"]["code"] == "bad_parameter"
    assert "frame-ancestors 'none'" in error.headers["content-security-policy"]
    denied = server.request("GET", "/api/ui/config?format=html")
    assert denied.status_code == 403 and Page(denied.text).dto()["error"]["code"] == "capability_required"
    assert server.request("GET", "/view?theme=dark").status_code == 400
    assert server.request("POST", "/view", json={}).status_code in {400, 404, 405}


def test_real_captured_html_pages_match_frozen_json_and_never_execute_payload(server, fake_upstream):
    token = server.exchange()["ui_token"]
    selected = line(server, fake_upstream.url, token)
    assert start(server, [selected["line_id"]], token).status_code == 200
    hostile = '</pre><script>globalThis.ccwaInjected=true</script><img src=x onerror="alert(1)">中文😀'
    with httpx.Client(trust_env=False) as client:
        for text in ("synthetic first", hostile):
            assert client.post(selected["proxy_url"]+"/v1/messages", json={"model": "synthetic", "max_tokens": 30,
                "messages": [{"role": "user", "content": text}]}).status_code == 200
    frozen = eventually(server, "/api/steps?limit=2", lambda value: len(value["data"].get("items", [])) == 2 and
        all(row["parse_state"] == "complete" for row in value["data"]["items"]))
    path = "/api/steps?"+urlencode({"snapshot_id": frozen["snapshot_id"], "limit": 1})
    original = server.request("GET", path).json()
    response = server.request("GET", path+"&format=html")
    assert response.status_code == 200, response.text
    page = Page(response.text)
    assert page.dto() == original
    assert "<script>globalThis" not in response.text and "<img" not in response.text
    continuation = next(target for target in page.links if "cursor=" in target and "format=html" in target)
    following = server.request("GET", continuation)
    assert following.status_code == 200, following.text
    assert Page(following.text).dto()["data"]["items"][0]["step_id"] != original["data"]["items"][0]["step_id"]
    # An Agent's JSON cursor is also readable as HTML without changing its signed budget.
    from_json = server.request("GET", html_url(original["next"]["page"]))
    assert Page(from_json.text).dto() == Page(following.text).dto()
    step = original["data"]["items"][0]
    detail = server.request("GET", f"/api/steps/{step['step_id']}?snapshot_id={frozen['snapshot_id']}").json()
    user = next(part for part in detail["data"]["parts"] if part["direction"] == "request" and part["role"] == "user")
    text_json = server.request("GET", user["read_link"]).json()
    text_html = server.request("GET", html_url(user["read_link"]))
    assert Page(text_html.text).dto() == text_json
    assert hostile in text_json["data"]["text"]
    raw_url = detail["data"]["raw_links"]["request"]
    raw = server.request("GET", raw_url)
    with_html = server.request("GET", html_url(raw_url))
    assert raw.content == with_html.content and with_html.headers["content-type"].startswith("application/octet-stream")
    directory = server.request("GET", "/view")
    assert "本机真实对象样例" in directory.text and step["step_id"] in directory.text
    links = Page(directory.text).links
    example = next(target for target in links if f"/api/steps/{step['step_id']}?" in target)
    assert server.request("GET", example).status_code == 200
    assert not server.request("GET", "/api/steps?format=json").text.startswith("<!doctype")
