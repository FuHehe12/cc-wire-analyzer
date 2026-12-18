# feature_ids: SEQ-01, SEQ-02, SEQ-03, SEQ-04, APP-04
"""Thread views reuse published timeline facts and its resumable query jobs."""
from dataclasses import replace
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import decode_step_id
from ccwa.core.scope import PageRequest, parse_scope_page
from ccwa.query.cursors import canonical
from ccwa.query.reads import restored_scope
from ccwa.query.thread_contracts import ROUTES
from ccwa.query.timeline_jobs import TimelineQueries


class ThreadQueries(TimelineQueries):
    OPERATION = "thread.query"

    def link(self, operation, context, scope, page, extras, path, job_id, number):
        return self.service.link(operation, context, scope, page, extras, path,
            {"offset": 0, "job": job_id, "number": number})


class ThreadService:
    def __init__(self, reads):
        self.reads, self.timeline = reads, reads.timeline
        self.raw, self.derived, self.artifacts, self.cursors = reads.raw, reads.derived, reads.artifacts, reads.cursors
        manager = self.timeline.jobs.manager if self.timeline.jobs else None
        self.jobs = ThreadQueries(self, manager) if manager else None

    async def execute(self, operation, arguments):
        from ccwa.query.prepared_reads import execute_prepared
        return await execute_prepared(self.read, operation, arguments, self.jobs.manager if self.jobs else None)

    @staticmethod
    def options(operation, extras):
        allowed = {"q", "tag"} if operation == "threads.list" else {
            "step_id", "native_actor_id", "native_scope"} if operation == "threads.resolve" else set()
        if set(extras) - allowed:
            raise bad_parameter(next(iter(set(extras)-allowed)), "unsupported_parameter")
        result = dict(extras)
        for key, value in result.items():
            if key == "tag":
                values = [value] if isinstance(value, str) else value
                if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 32 or any(
                        not isinstance(v, str) or not v or len(v) > 128 for v in values):
                    raise bad_parameter(key, "invalid_tags")
                result[key] = sorted(set(values))
            elif not isinstance(value, str) or not value or len(value) > (256 if key == "q" else 1024):
                raise bad_parameter(key, "expected_nonempty_text")
        if "step_id" in result:
            decode_step_id(result["step_id"])
        return result

    @staticmethod
    def route_scope(scope, operation, path):
        if path.get("id"):
            if scope.thread_id not in (None, path["id"]):
                raise AppError("cursor_mismatch", details={"field": "thread_id"})
            return replace(scope, thread_id=path["id"],
                include_descendants=True if operation == "threads.tree" else scope.include_descendants)
        return scope

    def context(self, operation, arguments):
        if operation not in ROUTES:
            raise AppError("unknown_operation")
        args = dict(arguments)
        path = args.pop("_context", {}).get("path", {})
        if args.get("include_descendants") in ("true", "false"):
            args["include_descendants"] = args["include_descendants"] == "true"
        extras = self.options(operation, {key: args.pop(key) for key in
            ("q", "tag", "step_id", "native_actor_id", "native_scope") if key in args})
        if operation == "threads.resolve" and "client_session_id" in args:
            # Resolve reported identity evidence, including conflicting signals.
            # Keep this selector out of Scope so returned thread links do not
            # accidentally exclude a record whose computed session is unknown.
            native_scope, _ = parse_scope_page({"client_session_id": args.pop("client_session_id")},
                now=datetime.now(timezone.utc), default_range="object")
            extras["native_session_id"] = native_scope.client_session_id
        value = self.cursors.decode(args["cursor"], operation) if args.get("cursor") else None
        if value:
            context = self.derived.get_snapshot(value["s"])
            scope, options, budget = restored_scope(context["scope"]), value["p"]["options"], value["b"]
            for key, item in args.items():
                expected = value["s"] if key == "snapshot_id" else budget.get(key, context["scope"].get(key))
                if key != "cursor" and item != expected:
                    raise AppError("cursor_mismatch", details={"field": key})
            if any(options.get(key) != item for key, item in extras.items()):
                raise AppError("cursor_mismatch")
            self.cursors.verify(value, {"scope": scope.to_dict(), "options": options, "path": path}, budget)
            return context, scope, PageRequest(**budget), options, path, value["p"]
        if operation in {"threads.get", "threads.tree"}:
            if not path.get("id"):
                raise bad_parameter("id", "object_id_required")
            if args.get("thread_id", path["id"]) != path["id"]:
                raise bad_parameter("thread_id", "path_thread_mismatch")
            args["thread_id"] = path["id"]
        if operation == "threads.tree":
            if args.get("include_descendants", True) not in (True, "true"):
                raise bad_parameter("include_descendants", "tree_requires_descendants")
            args["include_descendants"] = True
        if extras.get("step_id") and not args.get("snapshot_id"):
            args.setdefault("source", str(decode_step_id(extras["step_id"]).source_id))
        args.setdefault("max_bytes", 32768)
        if args.get("snapshot_id"):
            context = self.reads.narrow_context(self.derived.get_snapshot(args["snapshot_id"]), args)
            scope = restored_scope(context["scope"])
            for key, item in args.items():
                if key in context["scope"] and item != context["scope"][key]:
                    raise AppError("cursor_mismatch", details={"field": key})
            _, page = parse_scope_page({key: item for key, item in args.items() if key not in context["scope"]},
                now=datetime.now(timezone.utc), default_range="object", default_limit=20)
        else:
            scope, page = parse_scope_page(args, now=datetime.now(timezone.utc), default_limit=20,
                default_range="recent" if operation == "threads.list" and not args.get("launch_id") else "object")
            context = self.derived.freeze(scope.to_dict(), operation, "timeline_stable", self.reads.resolve_days(scope),
                session_id=scope.session, exclude_session=scope.exclude_session)
        if operation == "threads.resolve":
            native = bool(scope.client_session_id or extras.get("native_session_id") or extras.get("native_actor_id"))
            if not (native or extras.get("step_id") or scope.launch_id):
                raise bad_parameter("selector", "step_launch_or_native_identity_required")
            if native and len(scope.client) != 1:
                raise bad_parameter("client", "one_client_required_for_native_identity")
        return context, scope, page, extras, path, {"offset": 0}

    def scan(self, context, scope, *, before=None, previous=None, extras=None, operation=None):
        for entries, stats, before, finished in self.timeline.scan(context, scope,
                before=before, previous=previous, operation=operation, extras={"q": extras["q"]} if extras and extras.get("q") else None):
            compact = []
            for entry in entries:
                item = entry["timeline"]
                if "thread" not in item:
                    raise AppError("capability_unavailable", details={"required_capabilities": ["threads"],
                        "reason": "thread_projection_missing"})
                compact.append({"row": {key: entry["row"].get(key) for key in
                    ("thread_id", "step_id", "source_id", "client", "started_at", "status", "launch_id")},
                    "thread": item["thread"], "input_preview": item.get("input_preview"),
                    "keyword_match": entry.get("keyword_match", False),
                    "tool_count": len(item["calls"])})
            yield compact, stats, before, finished

    def read(self, operation, arguments):
        if operation == "threads.annotate":
            return self.annotate(arguments)
        context, scope, page, extras, path, position = self.context(operation, arguments)
        if self.jobs and (position.get("job") or self.jobs.should_defer(context)):
            return self.jobs.read(operation, context, scope, page, extras, path, position)
        entries, stats = [], None
        for batch, stats, _, _ in self.scan(context, scope, extras=extras, operation=operation):
            entries.extend(batch)
        items, project = self.prepare(operation, context, scope, extras, path, entries, stats)
        return self.page(operation, context, scope, page, extras, path, position["offset"], items, project, stats)

    def prepare(self, operation, context, scope, extras, path, entries, stats):
        from ccwa.query.thread_pages import summaries, tree_rows
        items = summaries(self, context, scope, entries)
        unresolved = sum(item["coverage"]["unresolved_steps"] for item in items)
        if operation == "threads.list":
            if extras.get("q"):
                needle = extras["q"].casefold()
                matched = {e["thread"]["thread_id"] for e in entries if e["keyword_match"]}
                items = [item for item in items if item["thread_id"] in matched or
                    needle in " ".join([item["title"], *item["tags"]]).casefold()]
            if extras.get("tag"):
                items = [item for item in items if set(extras["tag"]) <= set(item["tags"])]
            total = len(items)
            return items, lambda selected: {"items": selected, "total_items": total, "unresolved_step_count": unresolved}
        if operation == "threads.resolve":
            matched = {e["thread"]["thread_id"] for e in entries if self.native_match(e["thread"], scope, extras)
                       and (not extras.get("step_id") or e["row"]["step_id"] == extras["step_id"])}
            items = [item for item in items if item["thread_id"] in matched]
            total = len(items)
            selectors = [key for key, value in {"step_id": extras.get("step_id"), "launch_id": scope.launch_id,
                "client_session_id": extras.get("native_session_id", scope.client_session_id), "native_actor_id": extras.get("native_actor_id"),
                "native_scope": extras.get("native_scope")}.items() if value]
            status = "not_found" if not total else "unique" if total == 1 else "ambiguous"
            return items, lambda selected: {"status": status, "candidates": selected, "candidate_count": total,
                "matched_by": selectors, "unresolved_step_count": unresolved, "resolution_complete": stats["complete"]}
        own = next((item for item in items if item["thread_id"] == path["id"]), None)
        if own is None:
            if operation == "threads.get" and not any((scope.since, scope.until, scope.session, scope.exclude_session,
                    scope.client_session_id, scope.launch_id, scope.line_id, scope.client, scope.protocol, scope.provider,
                    scope.model, scope.kind, scope.status, scope.tool, scope.star is not None)):
                history = self.derived.thread_history(path["id"], context)
                if history["status"] in {"superseded", "ambiguous", "partial"}:
                    # Fresh links explicitly change the identity scope. Original labels
                    # remain attached to the requested ID, including split identities.
                    history["candidate_links"] = ["/api/threads/"+tid for tid in history["candidate_thread_ids"]]
                    annotation = self.artifacts.get_thread_annotation(path["id"], as_of_revision=context["annotation_revision"])
                    return [], lambda selected: {"thread": None, "annotation": annotation, "identity_resolution": history}
            raise AppError("not_found")
        if operation == "threads.get":
            annotation = self.artifacts.get_thread_annotation(path["id"], as_of_revision=context["annotation_revision"])
            history = self.derived.thread_history(path["id"], context)
            history["candidate_links"] = ["/api/threads/"+tid for tid in history["candidate_thread_ids"]]
            return [own], lambda selected: {"thread": selected[0], "annotation": annotation, "identity_resolution": history}
        rows = tree_rows(items, entries, path["id"])
        return rows, lambda selected: {"root_thread_id": path["id"], "items": selected,
            "total_items": len(rows), "includes_descendants": True, "recorded_only": True}

    @staticmethod
    def native_match(thread, scope, options):
        refs = thread["native_refs"]
        if options.get("native_scope") and not any(ref.get("namespace") == options["native_scope"] for ref in refs):
            return False
        for kind, value in (("session", options.get("native_session_id", scope.client_session_id)),
                            ("actor", options.get("native_actor_id"))):
            if value and not any(ref["type"] == kind and ref["value"] == value and
                    (not options.get("native_scope") or ref.get("namespace") == options["native_scope"]) for ref in refs):
                return False
        return True

    def annotate(self, arguments):
        body, supplied = arguments["_body"], arguments["_context"]
        tid = supplied["path"]["id"]
        # Verify the target against frozen published facts, including imported
        # sources and old days. An existence scan keeps each raw batch bounded.
        context, scope, _, extras, _, _ = self.context("threads.get",
            {"source": "all", "_context": {"path": {"id": tid}}})
        for batch, _, _, _ in self.scan(context, scope, extras=extras, operation="threads.get"):
            if batch:
                return self.artifacts.save_thread_annotation(tid, source_id=batch[0]["row"]["source_id"],
                    **body, reservation=supplied["reservation"])
        raise AppError("not_found")

    def link(self, operation, context, scope, page, extras, path, position):
        budget = {key: getattr(page, key) for key in ("limit", "max_bytes", "view", "format")}
        token = self.cursors.encode(operation, context["snapshot_id"], position | {"options": extras},
            params={"scope": scope.to_dict(), "options": extras, "path": path},
            expires_at=context["expires_at"]/1_000_000, budget=budget)
        route = ROUTES[operation].replace("{id}", quote(path.get("id", ""), safe=""))
        return route+"?"+urlencode({"cursor": token})

    def page(self, operation, context, scope, page, extras, path, offset, items, project, stats):
        value, _ = self.page_slice(operation, context, scope, page, extras, path, offset, items, project, stats)
        return value

    def page_slice(self, operation, context, scope, page, extras, path, offset, items, project, stats, *, job_link=None):
        take = min(page.limit, len(items)-offset)
        if take < 0:
            raise AppError("cursor_mismatch")
        while True:
            end = offset+take
            link = job_link if end < len(items) else None
            if end < len(items) and link is None:
                link = self.link(operation, context, scope, page, extras, path, {"offset": end})
            result = self.reads.envelope(project(items[offset:end]), context, stats, link)
            if len(canonical(result)) <= page.max_bytes:
                return result, end
            if take <= 1:
                raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_thread_budget"})
            take //= 2
