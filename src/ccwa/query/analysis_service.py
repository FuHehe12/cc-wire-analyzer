# feature_ids: APP-04, TOOL-01, TOOL-03, TOOL-04, TOOL-05, TOOL-07, NFR-11
"""Frozen analysis jobs and bounded result pages, shared by every adapter."""
import asyncio
from datetime import datetime, timezone
import hashlib
import time
from urllib.parse import quote, urlencode
from uuid import UUID

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import decode_step_id, parse_uuid
from ccwa.core.scope import PageRequest, parse_scope_page
from ccwa.analysis.search import terms
from ccwa.analysis.stats import Statistics
from ccwa.analysis.alignment import ALGORITHM
from ccwa.query.cursors import canonical
from ccwa.query.filtering import coverage
from ccwa.query.reads import restored_scope
from ccwa.store.analysis_cache import AnalysisCache
from ccwa.store.query_io import query_checkpoints

ROUTES = {"search.list": "/api/search", "stats.get": "/api/stats", "errors.list": "/api/errors",
          "unknowns.list": "/api/unknowns", "compare.get": "/api/compare", "tools.result": "/api/tool-calls/{id}/result",
          "instructions.list": "/api/instructions"}
BYTE_BUDGETS = {name: 32768 if name == "compare.get" else 65536 if name == "tools.result" else 16384 for name in ROUTES}
EXTRAS = {"search.list": ("q", "zone", "match"), "stats.get": ("group_by",), "errors.list": (),
          "unknowns.list": ("category",), "compare.get": ("a", "b", "part", "normalize"),
          "tools.result": ("occurrence_id", "offset_chars", "length_chars"), "instructions.list": ()}


def run_identity(operation, options, path, snapshot_id):
    identity = {"operation": operation, "options": options, "path": path, "snapshot_id": snapshot_id}
    if operation == "compare.get":
        identity["comparison_algorithm"] = ALGORITHM
    return identity


def check_run_version(run):
    # Completed results bypass comparison(), so admission and continuation must
    # enforce the version too. Never replace rows behind an old frozen cursor.
    identity = run["options"]
    if identity["operation"] == "compare.get" and identity.get("comparison_algorithm") != ALGORITHM:
        raise AppError("cursor_expired", details={"reason": "comparison_algorithm_changed"})


class DeferAnalysis(Exception):
    pass


class Trial:
    def __init__(self):
        self.deadline = time.monotonic()+.5

    def checkpoint(self, *args, **kwargs):
        if time.monotonic() >= self.deadline:
            raise DeferAnalysis()


class AnalysisService:
    OPERATION = "analysis.query"

    def __init__(self, reads, jobs, *, snapshots=None):
        self.reads, self.jobs, self.snapshots = reads, jobs, snapshots
        self.raw, self.derived, self.artifacts = reads.raw, reads.derived, reads.artifacts
        self.cursors = reads.cursors
        self.cache = AnalysisCache(self.artifacts)
        jobs.register(self.OPERATION, self.run, phases=("scan", "compare"), recoverable=True,
                      validate_retry=self.valid, auto_resume=True)

    def start(self):
        self.cache.start()
        return self

    def valid(self, record):
        try:
            self.derived.get_snapshot(record["input_snapshot"]["snapshot_id"])
            check_run_version(self.cache.get(record["args_safe"]["run_id"]))
            return True
        except AppError:
            return False

    async def execute(self, operation, arguments):
        from ccwa.query.prepared_reads import execute_prepared
        return await execute_prepared(self.read, operation, arguments, self.jobs)

    @staticmethod
    def options(operation, extras):
        result = dict(extras)
        if operation == "search.list":
            result.setdefault("match", "literal")
            terms(result.get("q"), result["match"])
            zones = result.get("zone", [])
            if isinstance(zones, str):
                zones = [zones]
            allowed = {d for d in ("request", "response")} | {d+"."+k for d in ("request", "response")
                for k in ("text", "reasoning", "tool_arguments", "tool_results", "parameters", "system", "tool_definitions")}
            if any(zone not in allowed for zone in zones):
                raise bad_parameter("zone", "unknown_zone")
            result["zone"] = sorted(set(zones))
        if operation == "stats.get":
            dimensions = result.get("group_by", ["model"])
            dimensions = [dimensions] if isinstance(dimensions, str) else dimensions
            Statistics(dimensions)
            result["group_by"] = list(dimensions)
        if operation == "compare.get":
            for name in ("a", "b"):
                if not isinstance(result.get(name), str):
                    raise bad_parameter(name, "required_reference")
                if result[name].startswith("st_"):
                    decode_step_id(result[name])
                else:
                    parse_uuid(result[name].removeprefix("snapshot:"), name)
            result.setdefault("part", "system")
            result.setdefault("normalize", True)
            if result["normalize"] in ("true", "false"):
                result["normalize"] = result["normalize"] == "true"
            if type(result["normalize"]) is not bool:
                raise bad_parameter("normalize", "expected_boolean")
        if operation == "tools.result" and not result.get("occurrence_id"):
            raise bad_parameter("occurrence_id", "required_occurrence")
        if operation == "unknowns.list" and result.get("category"):
            from ccwa.query.analysis_aggregate import CATEGORIES
            if result["category"] not in CATEGORIES:
                raise bad_parameter("category", "unknown_category")
        return result

    def context(self, operation, arguments):
        if operation not in ROUTES:
            raise AppError("unknown_operation")
        args = dict(arguments)
        path = args.pop("_context", {}).get("path", {})
        extras = {key: args.pop(key) for key in EXTRAS[operation] if key in args}
        cursor = self.cursors.decode(args["cursor"], operation) if args.get("cursor") else None
        if cursor:
            context = self.derived.get_snapshot(cursor["s"])
            scope, budget, options = restored_scope(context["scope"]), cursor["b"], cursor["p"]["options"]
            for name, item in args.items():
                expected = cursor["s"] if name == "snapshot_id" else budget.get(name, context["scope"].get(name))
                if name != "cursor" and item != expected:
                    raise AppError("cursor_mismatch", details={"field": name})
            if any(options.get(key) != value for key, value in extras.items()):
                raise AppError("cursor_mismatch")
            self.cursors.verify(cursor, {"scope": scope.to_dict(), "options": options, "path": path}, budget)
            return context, scope, PageRequest(**budget), options, path, cursor["p"]
        options = self.options(operation, extras)
        args.setdefault("max_bytes", BYTE_BUDGETS[operation])
        if args.get("snapshot_id"):
            context = self.derived.get_snapshot(args["snapshot_id"])
            context = self.reads.narrow_context(context, args)
            scope = restored_scope(context["scope"])
            for key, value in args.items():
                if key in context["scope"] and value != context["scope"][key]:
                    raise AppError("cursor_mismatch")
            _, page = parse_scope_page({k: v for k, v in args.items() if k not in context["scope"]},
                now=datetime.now(timezone.utc), default_range="object")
        else:
            scope, page = parse_scope_page(args, now=datetime.now(timezone.utc),
                default_range="object" if operation in {"compare.get", "tools.result"} else "recent")
            context = self.derived.freeze(scope.to_dict(), operation, "analysis_stable", self.reads.resolve_days(scope),
                session_id=scope.session, exclude_session=scope.exclude_session)
        required = "search" if operation == "search.list" else "timeline" if operation == "tools.result" or any(
            (scope.session, scope.exclude_session, scope.client_session_id, scope.thread_id, scope.kind,
             "thread_id" in options.get("group_by", ()))) else "protocol"
        if context["resolved_days"] and required not in context["capabilities"]:
            raise AppError("capability_unavailable", details={"required_capabilities": [required],
                "enabled_capabilities": context["capabilities"], "state": "not_enabled"})
        if scope.thread_id and context["resolved_days"] and "timeline" not in context["capabilities"]:
            raise AppError("capability_unavailable", details={"required_capabilities": ["timeline"], "state": "not_enabled"})
        return context, scope, page, options, path, {}

    def link(self, operation, context, scope, page, options, path, position):
        budget = {key: getattr(page, key) for key in ("limit", "max_bytes", "view", "format")}
        token = self.cursors.encode(operation, context["snapshot_id"], position | {"options": options},
            params={"scope": scope.to_dict(), "options": options, "path": path},
            expires_at=context["expires_at"]/1_000_000, budget=budget)
        return ROUTES[operation].replace("{id}", quote(path.get("id", ""), safe="")) + "?" + urlencode({"cursor": token})

    def read(self, operation, arguments):
        context, scope, page, options, path, position = self.context(operation, arguments)
        identity = run_identity(operation, options, path, context["snapshot_id"])
        if not position.get("run_id"):
            state = {"before": None, "coverage": coverage([]), "summary": {}}
            run_id = self.cache.completed(identity) or self.cache.create(identity, state, context["expires_at"])
            args = {"run_id": run_id, "snapshot_id": context["snapshot_id"]}
            job = None
            run = self.cache.get(run_id)
            if not run["done"]:
                with self.derived.read_session():
                    # Only the two frozen step projections, never text chunks.
                    # A deferred job reopens its own snapshot and has no such inputs.
                    projections = {} if operation == "compare.get" else None
                    if not self.should_defer(operation, context, options, projections):
                        try:
                            self.run(Trial(), args, projections=projections)
                        except DeferAnalysis:
                            pass
                        run = self.cache.get(run_id)
            position = {"run_id": run_id, "series": "items", "after": ""}
            if not run["done"]:
                key = str(UUID(hashlib.sha256(canonical(args)).hexdigest()[:32]))
                reservation = self.artifacts.idem_begin("shared", self.OPERATION, key, args)
                job = self.jobs.submit(reservation, args_safe=args, input_snapshot={"snapshot_id": context["snapshot_id"]},
                    object_ref={"type": "query", "snapshot_id": context["snapshot_id"]}, unit="steps")
                position["job"] = job["job_id"]
        else:
            job = self.jobs.get(position["job"]) if position.get("job") else None
            run = self.cache.get(position["run_id"])
        check_run_version(run)
        if run["options"] != identity:
            raise AppError("cursor_mismatch")
        if job and job["state"] in {"failed", "cancelled", "interrupted"}:
            raise AppError((job["error"] or {}).get("code", "busy"), details={"job_id": job["job_id"], "state": job["state"]})
        if job and job["state"] != "succeeded" or not run["done"]:
            stats = run["state"]["coverage"] | {"selected": None, "complete": False, "reasons": ["scan_pending"]}
            output = self.reads.envelope({"job": job}, context, stats,
                self.link(operation, context, scope, page, options, path, position))
            if len(canonical(output)) > page.max_bytes:
                raise AppError("input_too_large", details={"field": "max_bytes"})
            return output
        from ccwa.query.analysis_pages import result_page
        return result_page(self, operation, context, scope, page, options, path, position, run)

    def should_defer(self, operation, context, options, projections=None):
        if operation == "compare.get":
            from ccwa.query.analysis_compare import selected_parts
            # Conservative UTF-8 bound. Admission reads references, not bodies.
            characters = 0
            for side in ("a", "b"):
                for section, _, _ in selected_parts(self, options[side], options["part"], context, projections):
                    characters += section["length"] if section else 0
                    if characters*4 > 2*1024*1024:
                        return True
            return False
        return len(self.raw.catalog.list_locations(limit=33, catalog_revision=context["catalog_revision"],
            resolved_days=context["resolved_days"])) > 32

    @query_checkpoints()
    def run(self, job, args, *, projections=None):
        from ccwa.query.analysis_scan import scan
        from ccwa.query.analysis_compare import comparison
        run = self.cache.get(args["run_id"])
        check_run_version(run)
        if run["options"]["operation"] == "compare.get":
            comparison(self, job, run, self.derived.get_snapshot(args["snapshot_id"]), projections)
        else:
            with self.derived.read_session():
                scan(self, job, run, self.derived.get_snapshot(args["snapshot_id"]))
        options, operation, path = (run["options"][key] for key in ("options", "operation", "path"))
        params = {key: str(value).lower() if type(value) is bool else value for key, value in options.items()}
        params["snapshot_id"] = args["snapshot_id"]
        route = ROUTES[operation].replace("{id}", quote(path.get("id", ""), safe=""))
        return {"type": "analysis_pages", "run_id": run["id"], "snapshot_id": args["snapshot_id"],
                "read_link": route+"?"+urlencode(params, doseq=True)}
