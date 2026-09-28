# feature_ids: APP-05, APP-04, NFR-07, NFR-08
"""Outer read-only HTML adapter; bounded samples use the same query projections."""
import asyncio
import re
from urllib.parse import quote, urlencode

from ccwa.core.errors import AppError
from ccwa.query.html_assets import CSS, javascript
from ccwa.query.html_catalog import catalog
from ccwa.query.html_shell import HtmlContext, language, word
from ccwa.query.render import render

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
       "connect-src 'none'; img-src 'none'; object-src 'none'; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")


class HtmlBrowser:
    def __init__(self, registry, samples=None):
        self.registry, self.samples = registry, samples

    @staticmethod
    def wants(request):
        return request.method == "GET" and (request.path == "/view" or request.query.get("format") == "html")

    @staticmethod
    def parameters(request):
        """HTML is presentation only; domain queries retain JSON cursor budgets."""
        pairs = list(request.query.items())
        if request.method == "GET" and request.query.get("format") == "html":
            # Preserve duplicate-format rejection in the common Registry validator.
            if len(request.query.getall("format", [])) == 1:
                pairs = [(key, value) for key, value in pairs if key != "format"]
        return pairs

    def allowed(self, path):
        try:
            spec = self.registry.by_route("GET", path)
            return spec.audience == "shared" and spec.effect == "read"
        except AppError:
            return False

    def context(self, request, operation_id=None):
        lang = language(request.headers.get("Accept-Language"))
        spec = self.registry.get(operation_id) if operation_id else None
        pairs = [(key, value) for key, value in request.query.items() if key != "format"]
        url = request.path+("?"+urlencode(pairs) if pairs else "")
        return HtmlContext(title=operation_id or word("browser", lang), summary=spec.summary if spec else "",
            lang=lang, json_url=url if request.path.startswith("/api/") else "/api/ai-guide", allowed_link=self.allowed)

    def response(self, request, data, *, operation_id=None, status=200):
        from aiohttp import web
        return web.Response(text=render(data, "html", html_context=self.context(request, operation_id)),
            content_type="text/html", status=status, headers={"Content-Security-Policy": CSP,
                "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    def error(self, request, payload, *, status):
        return self.response(request, payload, status=status)

    def add_routes(self, app):
        from aiohttp import web

        async def directory(request):
            if request.query:
                raise AppError("bad_parameter", details={"field": "parameters", "reason": "unsupported_parameter"})
            examples = await self.examples()
            context = self.context(request)
            return web.Response(text=catalog(self.registry.specs(), examples, context), content_type="text/html",
                headers={"Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})

        async def stylesheet(request):
            return web.Response(text=CSS, content_type="text/css", headers={"X-Content-Type-Options": "nosniff"})

        async def script(request):
            return web.Response(text=javascript(), content_type="text/javascript", headers={"X-Content-Type-Options": "nosniff"})

        app.router.add_get("/view", directory)
        app.router.add_get("/view/assets/browser.css", stylesheet)
        app.router.add_get("/view/assets/browser.js", script)

    async def examples(self):
        """Bounded fresh observations, never UI operations, POST or a hidden backend."""
        sampler = Sampler(self.registry, self.samples)
        await sampler.collect()
        return {spec.operation_id: sampler.example(spec) for spec in self.registry.specs()}


class Sampler:
    SEEDS = ("steps.list", "snapshots.list", "clients.list")

    def __init__(self, registry, samples=None):
        self.registry, self.observations = registry, {}
        self.samples = samples
        self.gate = asyncio.Semaphore(2)

    async def read(self, operation, params=None, path=None):
        try:
            spec = self.registry.get(operation)
            if spec.method != "GET" or spec.audience != "shared" or spec.effect != "read":
                return None
            props = spec.params_schema.get("properties", {})
            args = {key: value for key, value in (params or {}).items() if key in props}
            async with self.gate:
                async with asyncio.timeout(.75):
                    result = await self.registry.execute_call(operation, args,
                        context={"principal": "shared", "owner": "html_browser", "path": path or {}})
            self.observations[operation] = result
            return result
        except (AppError, TimeoutError):
            return None

    async def collect(self):
        try:
            async with asyncio.timeout(2):
                if self.samples:
                    try:
                        self.observations.update(await asyncio.to_thread(self.samples))
                    except AppError:
                        pass  # No usable published sample; the catalog labels reference syntax.
                await asyncio.gather(*(self.read(operation, {"limit": 3}) for operation in self.SEEDS
                                       if operation not in self.observations))
                step = self.first("steps.list")
                snapshot = self.first("snapshots.list")
                follow = []
                if step:
                    follow.append(self.read("steps.get", {"snapshot_id": self.snapshot("steps.list")}, {"id": step["step_id"]}))
                if snapshot:
                    follow.append(self.read("snapshots.get", {}, {"id": snapshot["prompt_snapshot_id"]}))
                if follow:
                    await asyncio.gather(*follow)
        except TimeoutError:
            # The catalog states that unsuccessful sampling is not proof of absence.
            return

    def data(self, operation):
        result = self.observations.get(operation, {})
        return result.get("data", result)

    def items(self, operation):
        data = self.data(operation)
        return data.get("items", []) if isinstance(data, dict) else []

    def first(self, operation):
        return next(iter(self.items(operation)), None)

    def snapshot(self, operation):
        return self.observations.get(operation, {}).get("snapshot_id")

    def example(self, spec):
        if spec.method != "GET" or spec.audience != "shared":
            return {}
        name, params, path, observed = spec.operation_id, {}, {}, False
        step, session, tool = self.first("steps.list"), self.first("sessions.list"), self.first("tools.list")
        snapshot, client, source = self.first("snapshots.list"), self.first("clients.list"), self.first("sources.list")
        if name.startswith("steps.") and name != "steps.list":
            if not step:
                return {}
            path["id"], observed = step["step_id"], True
            params["snapshot_id"] = self.snapshot("steps.list")
            if name == "steps.part":
                parts = self.data("steps.get").get("parts", [])
                if not parts:
                    return {}
                path["part"] = parts[0]["part_id"]
                params["field"] = parts[0]["field"]
            if name == "steps.raw":
                params["direction"] = "request"
        elif name.startswith("sessions.") and name != "sessions.list":
            if not session:
                return {}
            path["id"], observed = session["session_id"], True
            params["snapshot_id"] = self.snapshot("sessions.list")
        elif name in {"tools.get", "tools.result"}:
            if not tool or "tool_call_id" not in tool:
                return {}
            path["id"], observed = tool["tool_call_id"], True
            params["snapshot_id"] = self.snapshot("tools.list")
            if name == "tools.result":
                if not tool["result_occurrences"]:
                    return {}
                params["occurrence_id"] = tool["result_occurrences"][0]
        elif name in {"snapshots.get", "snapshots.part"}:
            if not snapshot:
                return {}
            path["id"], observed = snapshot["prompt_snapshot_id"], True
            if name == "snapshots.part":
                sections = self.data("snapshots.get").get("sections", [])
                if not sections:
                    return {}
                path["part"] = sections[0]["section_id"]
        elif name.startswith("clients.") and "{name}" in spec.path:
            if not client:
                return {}
            path["name"], observed = client["client"], True
        elif name == "sources.dates":
            if not source:
                return {}
            path["id"], observed = source["source_id"], True
        elif name == "compare.get":
            if not step:
                return {}
            candidates = self.items("steps.list")
            params.update(a=step["step_id"], b=candidates[-1]["step_id"], part="system")
            observed = True
        elif name == "search.list":
            # A word from an observed preview is an honest example, not a claim of a hit.
            preview = step.get("preview") if step else None
            if not isinstance(preview, str) or not preview.strip():
                return {}
            params["q"] = preview.strip()[:40]
            observed = True
        elif name == "jobs.get":
            job = next((data.get("job") for result in self.observations.values()
                if isinstance(data := result.get("data", result), dict) and data.get("job")), None)
            if not job:
                return {}
            path["id"], observed = job["job_id"], True
        unresolved = set(re.findall(r"\{([a-z_]+)\}", spec.path))-path.keys()
        if unresolved:
            return {}
        props = spec.params_schema.get("properties", {})
        params = {key: value for key, value in params.items() if key in props and value is not None}
        try:
            self.registry.validate_params(name, params)
        except AppError:
            return {}
        url = spec.path
        for key, value in path.items():
            url = url.replace("{"+key+"}", quote(str(value), safe=""))
        if params:
            url += "?"+urlencode(params, doseq=True)
        return {"url": url, "kind": "local_example" if observed else "read_example"}
