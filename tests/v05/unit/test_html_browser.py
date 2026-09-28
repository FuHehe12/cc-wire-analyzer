"""HTML stays an exact DTO view; injected text cannot become navigation or code."""
import asyncio
import copy
import json
from html.parser import HTMLParser
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from multidict import MultiDict

from ccwa.app.html_browser import HtmlBrowser, Sampler, CSP
from ccwa.core.errors import AppError
from ccwa.core.schema import object_schema
from ccwa.query.html_assets import javascript
from ccwa.query.html_shell import HtmlContext, language, safe_link
from ccwa.query.html_views import MAX_INPUT_BYTES
from ccwa.query.registry import OperationSpec, Registry
from ccwa.query.render import render


class Parsed(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.links, self.scripts, self.events, self.json_text = [], [], [], []
        self.in_json = False
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self.links.append(attrs["href"])
        if tag == "script":
            self.scripts.append(attrs)
        self.events.extend(name for name in attrs if name.startswith("on"))
        if tag == "pre" and "data-json" in attrs:
            self.in_json = True

    def handle_endtag(self, tag):
        if tag == "pre":
            self.in_json = False

    def handle_data(self, data):
        if self.in_json:
            self.json_text.append(data)


def registered(registry, name, route, data, *, method="GET", audience="shared", params=None, calls=None):
    spec = OperationSpec(name, method, route, "Synthetic <description>", ("APP-05",), ("Q-01",) if audience == "shared" and method == "GET" else (),
        params or object_schema({"format": {"enum": ["json", "markdown", "html"]}}, []), {"type": "object"},
        input_schema=object_schema({}) if method == "POST" else None, effect="write" if method == "POST" else "read", audience=audience)
    def handler(args):
        if calls is not None:
            calls.append((name, args))
        return copy.deepcopy(data)
    registry.register(spec, handler)


def request(path="/api/steps", pairs=(), method="GET", language="en"):
    return SimpleNamespace(path=path, query=MultiDict(pairs), method=method, headers={"Accept-Language": language})


def test_exact_dto_escaping_nested_tables_raw_json_and_safe_continuation():
    registry = Registry()
    registered(registry, "steps.list", "/api/steps", {})
    registered(registry, "ui.secret", "/api/ui/secret", {}, audience="ui")
    browser = HtmlBrowser(registry)
    hostile = '</pre><script>alert("x")</script><img src=x onerror=alert(1)>\n```中文😀'
    dto = {"data": {"items": [{"step_id": "s1", "text": hostile, "null": None, "empty": [],
        "read_link": "javascript:alert(1)", "details_link": "/api/ui/secret"}]}, "coverage": {"selected": 1},
        "next": {"page": "/api/steps?cursor=signed", "parts": []}, "snapshot_id": "frozen", "as_of": "now", "truncated": True}
    original = copy.deepcopy(dto)
    source = render(dto, "html", html_context=browser.context(request(pairs=[("format", "html")]), "steps.list"))
    page = Parsed(source)
    assert dto == original == json.loads("".join(page.json_text))
    assert page.scripts == [{"src": "/view/assets/browser.js", "defer": None}]
    assert not page.events and "<img" not in source and "&lt;script&gt;" in source
    assert "/api/steps?cursor=signed&format=html" in page.links
    assert not any("ui/secret" in link or "javascript:" in link for link in page.links)
    assert "<table>" in source and "More content remains" in source
    assert json.loads(render(dto)) == dto


@pytest.mark.parametrize("url", ["https://example.invalid/api/steps", "//example.invalid/api/steps", "//[invalid", "/api/../internal/ui-session", "/api/%2e%2e/internal/ui-session", "/api/steps\\evil", "/api/steps#javascript", "\n/api/steps", "data:text/html,x"])
def test_navigation_rejects_external_and_obfuscated_urls(url):
    assert safe_link(url, HtmlContext(allowed_link=lambda path: True)) is None


def test_browser_format_stays_outside_domain_and_duplicate_parameter_still_fails():
    value = request(pairs=[("cursor", "signed"), ("format", "html"), ("model", "a"), ("model", "b")])
    assert HtmlBrowser.parameters(value) == [("cursor", "signed"), ("model", "a"), ("model", "b")]
    assert HtmlBrowser.parameters(request(pairs=[("format", "json")])) == [("format", "json")]
    duplicate = request(pairs=[("format", "html"), ("format", "html")])
    assert len(HtmlBrowser.parameters(duplicate)) == 2
    assert not HtmlBrowser.wants(request(pairs=[("format", "html")], method="POST"))


def test_rendered_size_limit_is_explicit_and_keeps_original_json_link():
    context = HtmlContext(json_url="/api/steps?cursor=signed", allowed_link=lambda path: path == "/api/steps")
    result = render({"text": "😀"*(MAX_INPUT_BYTES//4+1)}, "html", html_context=context)
    assert "input_bytes" in result and f"{MAX_INPUT_BYTES:,}" in result
    assert "/api/steps?cursor=signed" in Parsed(result).links
    assert "data-json" not in result and "<table>" not in result


def test_error_uses_local_catalog_message_and_action_never_dynamic_navigation():
    payload = AppError("cursor_expired", message="<img src=x>").to_dict("test-id")
    source = render(payload, "html", html_context=HtmlContext(lang="ja"))
    assert "&lt;img src=x&gt;" in source and "<img" not in source
    assert "data-ja=" in source and "data-localized" in source
    assert not any(link.startswith("/api/") for link in Parsed(source).links)
    assert "connect-src 'none'" in CSP and "unsafe-inline" not in CSP


def test_chrome_preferences_have_separate_session_key_and_no_fetch_or_tokens():
    source = javascript()
    assert "ccwa.api-browser.preferences" in source and "sessionStorage" in source
    assert "textContent" in source
    assert all(term not in source for term in ("innerHTML", "fetch(", "localStorage", "UI-Token", "postMessage", "eval("))
    assert language("fr-FR, ja;q=0.8") == "ja"


def test_registry_catalog_samples_real_ids_without_executing_ui_or_post():
    registry, calls = Registry(), []
    registered(registry, "steps.list", "/api/steps", {"data": {"items": [{"step_id": "observed-step", "preview": "actual local words"}]}, "snapshot_id": "snapshot"}, calls=calls)
    registered(registry, "steps.get", "/api/steps/{id}", {"data": {"parts": [{"part_id": "part/one", "field": "text"}]}}, calls=calls)
    registered(registry, "steps.part", "/api/steps/{id}/parts/{part}", {}, calls=calls)
    registered(registry, "ui.secret", "/api/ui/secret", {}, audience="ui", calls=calls)
    registered(registry, "recording.start", "/api/recording/start", {}, method="POST", calls=calls)
    browser = HtmlBrowser(registry)
    examples = asyncio.run(browser.examples())
    assert examples["steps.get"]["url"] == "/api/steps/observed-step"
    assert examples["steps.part"]["url"] == "/api/steps/observed-step/parts/part%2Fone"
    assert examples["ui.secret"] == examples["recording.start"] == {}
    assert [item[0] for item in calls] == ["steps.list", "steps.get"]
    assert all(item[1]["_context"]["principal"] == "shared" for item in calls)


def test_empty_and_unavailable_samples_are_reference_not_invented_identifiers():
    registry = Registry()
    registered(registry, "steps.list", "/api/steps", {"data": {"items": []}})
    registered(registry, "steps.get", "/api/steps/{id}", {})
    registered(registry, "compare.get", "/api/compare", {})
    examples = asyncio.run(HtmlBrowser(registry).examples())
    assert examples["steps.get"] == examples["compare.get"] == {}
    assert examples["steps.list"]["kind"] == "read_example"


def test_sampling_deadline_returns_partial_observations_honestly():
    registry = Registry()
    registered(registry, "steps.list", "/api/steps", {})
    async def slow(*args, **kwargs):
        await asyncio.sleep(10)
    registry.execute_call = slow
    sampler = Sampler(registry)
    asyncio.run(sampler.collect())
    assert not sampler.observations


def test_directory_sampling_never_starts_full_history_scan_jobs():
    registry, calls = Registry(), []
    for name, path in (("steps.list", "/api/steps"), ("sessions.list", "/api/sessions"),
                       ("tools.list", "/api/tool-calls"), ("sources.list", "/api/sources")):
        registered(registry, name, path, {"data": {"job": {"job_id": "unwanted-scan"}}}, calls=calls)
    asyncio.run(HtmlBrowser(registry).examples())
    assert not {"sessions.list", "tools.list", "sources.list"} & {name for name, _ in calls}


def test_catalog_uses_live_registry_and_has_no_write_or_ui_navigation():
    from ccwa.query.html_catalog import catalog
    registry = Registry()
    registered(registry, "runtime.get", "/api/runtime", {})
    registered(registry, "steps.get", "/api/steps/{id}", {})
    registered(registry, "recording.start", "/api/recording/start", {}, method="POST")
    registered(registry, "ui.secret", "/api/ui/secret", {}, audience="ui")
    browser = HtmlBrowser(registry)
    output = catalog(registry.specs(), asyncio.run(browser.examples()), browser.context(request("/view")))
    page = Parsed(output)
    assert all(spec.operation_id in output for spec in registry.specs())
    assert "Reference syntax" in output and "Mutation" in output and "Desktop permission" in output
    assert "/api/runtime?format=html" in page.links
    assert not any("recording/start" in link or "/ui/" in link or "{id}" in link for link in page.links)
    assert "Synthetic &lt;description&gt;" in output


def test_escape_expansion_obeys_html_limit_without_silent_partial_view():
    from ccwa.query.html_views import MAX_HTML_BYTES
    context = HtmlContext(json_url="/api/steps", allowed_link=lambda path: True)
    output = render({"text": "<"*600000}, "html", html_context=context)
    assert "rendered_bytes" in output and f"{MAX_HTML_BYTES:,}" in output
    assert "data-json" not in output and "/api/steps" in Parsed(output).links


def test_named_compare_links_keep_sides_and_raw_links_remain_binary():
    context = HtmlContext(allowed_link=lambda path: path.startswith("/api/"))
    output = render({"section_links": {"a": None, "b": "/api/compare?cursor=b"},
        "raw_link": "/api/steps/observed/raw?direction=request"}, "html", html_context=context)
    page = Parsed(output)
    assert "/api/compare?cursor=b&format=html" in page.links
    assert "/api/steps/observed/raw?direction=request" in page.links
