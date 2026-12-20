# feature_ids: APP-02, APP-04, REC-04, REC-07, REC-08, REC-09, TOOL-07
"""Source discovery and UI query helpers; every read uses common Scope and leases."""
import asyncio
import hashlib
from datetime import datetime, timezone
from urllib.parse import quote, urlencode
from uuid import UUID

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import parse_uuid
from ccwa.core.scope import PageRequest, parse_scope_page
from ccwa.query.analysis_service import Trial, DeferAnalysis
from ccwa.query.cursors import canonical
from ccwa.query.discovery_facets import FIELDS, initial, require_filters
from ccwa.query.filtering import coverage
from ccwa.query.reads import restored_scope
from ccwa.store.analysis_cache import AnalysisCache
from ccwa.store.query_io import query_checkpoints

ROUTES = {"sources.list": "/api/sources", "sources.dates": "/api/sources/{id}/dates",
          "ui.filters.get": "/api/ui/filters", "ui.steps.changes": "/api/ui/steps/changes"}


class DiscoveryService:
    OPERATION = "discovery.query"

    def __init__(self, reads, jobs):
        self.reads, self.jobs = reads, jobs
        self.raw, self.derived, self.artifacts, self.cursors = reads.raw, reads.derived, reads.artifacts, reads.cursors
        self.cache = AnalysisCache(self.artifacts)
        jobs.register(self.OPERATION, self.run, phases=("scan",), recoverable=True, validate_retry=self.valid, auto_resume=True)

    def start(self):
        from ccwa.store.discovery import prepare
        prepare(self.raw.catalog)
        self.cache.start()
        return self

    def valid(self, record):
        try:
            self.derived.get_snapshot(record["input_snapshot"]["snapshot_id"])
            self.cache.get(record["args_safe"]["run_id"])
            return True
        except AppError:
            return False

    async def execute(self, operation, arguments):
        return await asyncio.to_thread(self.read, operation, arguments)

    def context(self, operation, arguments):
        args = dict(arguments)
        path = args.pop("_context", {}).get("path", {})
        raw_fields = args.pop("fields", None)
        if raw_fields is not None and operation != "ui.filters.get":
            raise bad_parameter("fields", "unsupported_parameter")
        if operation == "sources.dates":
            source = str(parse_uuid(path.get("id"), "source_id"))
            path = {"id": source}
            chosen = args.get("source")
            if chosen == "local":
                chosen = str(self.raw.catalog.source_id)
            if chosen not in (None, "all", source):
                raise bad_parameter("source", "path_source_mismatch")
        cursor = self.cursors.decode(args["cursor"], operation) if args.get("cursor") else None
        if cursor:
            context = self.derived.get_snapshot(cursor["s"])
            scope, options, budget = restored_scope(context["scope"]), cursor["p"]["options"], cursor["b"]
            for key, value in args.items():
                expected = cursor["s"] if key == "snapshot_id" else budget.get(key, context["scope"].get(key))
                if key != "cursor" and value != expected:
                    raise AppError("cursor_mismatch", details={"field": key})
            if raw_fields is not None and self.fields(raw_fields) != options["fields"]:
                raise AppError("cursor_mismatch", details={"field": "fields"})
            self.cursors.verify(cursor, {"scope": scope.to_dict(), "options": options, "path": path}, budget)
            return context, scope, PageRequest(**budget), options, path, cursor["p"]
        options = {"fields": self.fields(raw_fields)} if operation == "ui.filters.get" else {}
        if args.get("snapshot_id"):
            context = self.derived.get_snapshot(args["snapshot_id"])
            context = self.reads.narrow_context(context, args)
            scope = restored_scope(context["scope"])
            for key, value in args.items():
                if key in context["scope"] and value != context["scope"][key]:
                    raise AppError("cursor_mismatch", details={"field": key})
            _, page = parse_scope_page({key: value for key, value in args.items() if key not in context["scope"]},
                now=datetime.now(timezone.utc), default_range="object")
        else:
            if operation == "sources.dates":
                args["source"] = path["id"]
            scope, page = parse_scope_page(args, now=datetime.now(timezone.utc),
                default_range="all" if operation.startswith("sources.") else "recent")
            context = self.derived.freeze(scope.to_dict(), operation, "discovery_stable", self.reads.resolve_days(scope),
                session_id=scope.session, exclude_session=scope.exclude_session)
        if operation == "sources.dates" and scope.source not in (path["id"], "local" if path["id"] == str(self.raw.catalog.source_id) else ""):
            raise AppError("cursor_mismatch", details={"field": "source"})
        require_filters(scope, context)
        return context, scope, page, options, path, {}

    @staticmethod
    def fields(value):
        value = FIELDS if value is None else [value] if isinstance(value, str) else value
        if not isinstance(value, (list, tuple)) or not value or any(field not in FIELDS for field in value) or len(set(value)) != len(value):
            raise bad_parameter("fields", "distinct_known_facet_fields")
        return [field for field in FIELDS if field in value]

    def link(self, operation, context, scope, page, options, path, position):
        budget = {key: getattr(page, key) for key in ("limit", "max_bytes", "view", "format")}
        token = self.cursors.encode(operation, context["snapshot_id"], position | {"options": options},
            params={"scope": scope.to_dict(), "options": options, "path": path},
            expires_at=context["expires_at"]/1_000_000, budget=budget)
        route = ROUTES[operation].replace("{id}", quote(path.get("id", ""), safe=""))
        return route+"?"+urlencode({"cursor": token})

    def read(self, operation, arguments):
        if operation == "vocabulary.get":
            from ccwa.query.vocabulary import read
            return read(arguments)
        if operation == "ui.steps.changes":
            from ccwa.query.discovery_changes import count_new
            return count_new(self, arguments)
        if operation not in ROUTES:
            raise AppError("unknown_operation")
        context, scope, page, options, path, position = self.context(operation, arguments)
        identity = {"operation": operation, "snapshot_id": context["snapshot_id"], "options": options, "path": path}
        job = None
        if not position.get("run_id"):
            state = {"before": None, "coverage": coverage([]), "uncertain": 0}
            if operation == "ui.filters.get":
                state.update(fields=options["fields"], facets=initial(options["fields"], context))
            run_id = self.cache.completed(identity) or self.cache.create(identity, state, context["expires_at"])
            args = {"run_id": run_id, "snapshot_id": context["snapshot_id"]}
            run = self.cache.get(run_id)
            if not run["done"] and not self.should_defer(context):
                try:
                    self.run(Trial(), args)
                except DeferAnalysis:
                    pass
                run = self.cache.get(run_id)
            position = {"run_id": run_id, "after": ""}
            if not run["done"]:
                key = str(UUID(hashlib.sha256(canonical(args)).hexdigest()[:32]))
                principal = "ui" if operation.startswith("ui.") else "shared"
                reservation = self.artifacts.idem_begin(principal, self.OPERATION, key, args)
                job = self.jobs.submit(reservation, args_safe=args, input_snapshot={"snapshot_id": context["snapshot_id"]},
                    object_ref={"type": "query", "snapshot_id": context["snapshot_id"]}, unit="steps")
                position["job"] = job["job_id"]
        else:
            if position.get("job"):
                job = self.jobs.get(position["job"])
            run = self.cache.get(position["run_id"])
        if run["options"] != identity:
            raise AppError("cursor_mismatch")
        if job and job["state"] in {"failed", "cancelled", "interrupted"}:
            raise AppError((job["error"] or {}).get("code", "busy"), details={"job_id": job["job_id"], "state": job["state"]})
        if (job and job["state"] != "succeeded") or not run["done"]:
            result = self.reads.envelope({"job": job}, context,
                run["state"]["coverage"] | {"selected": None, "complete": False, "reasons": ["scan_pending"]},
                self.link(operation, context, scope, page, options, path, position))
        else:
            from ccwa.query.discovery_pages import page as result_page
            result = result_page(self, operation, context, scope, page, options, path, position, run)
        if len(canonical(result)) > page.max_bytes:
            raise AppError("input_too_large", details={"field": "max_bytes"})
        return result

    def should_defer(self, context):
        return len(self.raw.catalog.list_locations(limit=33, catalog_revision=context["catalog_revision"],
            resolved_days=context["resolved_days"])) > 32

    @query_checkpoints()
    def run(self, job, args):
        from ccwa.query.discovery_scan import scan
        run = self.cache.get(args["run_id"])
        with self.derived.read_session():
            context = self.derived.get_snapshot(args["snapshot_id"])
            scan(self, job, run, context, restored_scope(context["scope"]))
        options = run["options"]
        route = ROUTES[options["operation"]].replace("{id}", quote(options["path"].get("id", ""), safe=""))
        return {"type": "discovery_pages", "run_id": run["id"], "snapshot_id": context["snapshot_id"],
            "read_link": route+"?"+urlencode(options["options"] | {"snapshot_id": context["snapshot_id"]}, doseq=True)}
