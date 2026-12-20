# feature_ids: SEQ-01, SEQ-03, SEQ-04, SEQ-05, TOOL-01, APP-04
"""Frozen timeline queries through store APIs only; common filters precede counts."""
import asyncio
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.core.scope import PageRequest, parse_scope_page
from ccwa.query.cursors import Cursors, canonical
from ccwa.query.reads import ReadService, restored_scope
from ccwa.query.filtering import matches, coverage
from ccwa.query.timeline_projection import summary_membership, timing_table, changes_table, graph_page, subagent_relations
from ccwa.query.timeline_projection import grouped_results, result_order
from ccwa.timeline.threads import RELATION_TYPES
from ccwa.timeline.timing import difference
from ccwa.timeline.types import TimePoint
from ccwa.protocol.types import to_dict
from ccwa.store.read_session import read_records


class TimelineService:
    def __init__(self, raw, derived, artifacts, *, reads=None, jobs=None):
        self.raw, self.derived, self.artifacts = raw, derived, artifacts
        if reads is None:
            self.reads = ReadService(raw, derived, artifacts, jobs=jobs)
            # Use the already assembled reciprocal service, not another pool.
            self.cursors = self.reads.cursors
            self.jobs = self.reads.timeline.jobs
        else:
            self.reads, self.cursors = reads, reads.cursors
            from ccwa.query.timeline_jobs import TimelineQueries
            self.jobs = TimelineQueries(self, jobs) if jobs else None

    async def execute(self, operation, arguments):
        return await asyncio.to_thread(self.read, operation, arguments)

    def entity(self, record, context, *, compact=False):
        ref = next((x["generation_ref"] for x in context["cache_generation"]
                    if x["source_id"] == record["source_id"] and x["day"] == record["day"]), None)
        if ref is None:
            return None
        try:
            if compact:
                from ccwa.store.query_projection import timeline_summary
                return timeline_summary(self.derived, DayRef(record["source_id"], record["day"]), record["step_id"], ref)
            return self.derived.read_entity(DayRef(record["source_id"], record["day"]), "timeline", record["step_id"], ref)
        except AppError as error:
            if error.code != "not_found":
                raise
            return None

    def context(self, operation, arguments):
        args = dict(arguments)
        path = args.pop("_context", {}).get("path", {})
        extras = {k: args.pop(k) for k in ("group_by", "fields", "q", "order", "turn_id", "occurrences") if k in args}
        if operation == "tools.get":
            extras["_call"] = path["id"]
        if "occurrences" in extras and (operation != "tools.get" or extras["occurrences"] not in {"all", "distinct"}):
            raise AppError("bad_parameter", details={"field":"occurrences"})
        if "turn_id" in extras and (operation != "sessions.timeline" or not isinstance(extras["turn_id"], str) or not extras["turn_id"]):
            raise AppError("bad_parameter", details={"field": "turn_id"})
        if operation == "sessions.list" and "fields" in extras and extras["fields"] != "counts":
            raise AppError("bad_parameter", details={"field": "fields"})
        if operation == "sessions.timeline" and extras.get("fields", "graph") not in {"graph", "relations"}:
            raise AppError("bad_parameter", details={"field": "fields"})
        value = self.cursors.decode(args["cursor"], operation) if args.get("cursor") else None
        if value:
            context = self.derived.get_snapshot(value["s"])
            scope, budget, options = self.route_scope(restored_scope(context["scope"]), operation, path), value["b"], value["p"]["options"]
            for name, item in args.items():
                expected = value["s"] if name == "snapshot_id" else budget.get(name, scope.to_dict().get(name))
                if name != "cursor" and item != expected:
                    raise AppError("cursor_mismatch", details={"field": name})
            if any(options.get(k) != v for k, v in extras.items()):
                raise AppError("cursor_mismatch")
            self.cursors.verify(value, {"scope": scope.to_dict(), "options": options, "path": path}, budget)
            return context, scope, PageRequest(**budget), options, path, value["p"]
        if operation.startswith("sessions.") and path.get("id"):
            if args.get("session", path["id"]) != path["id"]:
                raise AppError("bad_parameter", details={"field": "session"})
            args["session"] = path["id"]
        default = 20 if operation == "sessions.list" else 300 if extras.get("fields") in {"timing", "changes"} else 50
        if extras.get("fields") == "relations":
            args.setdefault("max_bytes", 16384)
        if extras.get("fields") in {"timing", "changes"}:
            args.setdefault("max_bytes", 32768)
        if args.get("snapshot_id"):
            context = self.derived.get_snapshot(args["snapshot_id"])
            context = self.reads.narrow_context(context, args)
            scope = self.route_scope(restored_scope(context["scope"]), operation, path)
            for name, item in args.items():
                if name in context["scope"] and item != scope.to_dict()[name]:
                    raise AppError("cursor_mismatch", details={"field": name})
            _, page = parse_scope_page({k: v for k, v in args.items() if k not in context["scope"]},
                now=datetime.now(timezone.utc), default_range="object", default_limit=default)
        else:
            scope, page = parse_scope_page(args, now=datetime.now(timezone.utc),
                default_range="recent" if operation in {"sessions.list", "tools.list", "steps.list"} else "object", default_limit=default)
            days = self.reads.resolve_days(scope)
            context = self.derived.freeze(scope.to_dict(), operation, "timeline_stable", days,
                session_id=scope.session, exclude_session=scope.exclude_session)
        return context, scope, page, extras, path, {"offset": 0}

    @staticmethod
    def route_scope(scope, operation, path):
        # A directory snapshot may be narrowed to one object, without changing
        # its days, generations, annotations or membership revision. Never widen
        # an already session-scoped snapshot to a different session.
        if operation.startswith("sessions.") and path.get("id"):
            if scope.session not in (None, path["id"]):
                raise AppError("cursor_mismatch", details={"field": "session"})
            return replace(scope, session=path["id"])
        return scope

    def scan(self, context, scope, *, before=None, previous=None, extras=None, operation=None):
        # A background scan releases connections at each persisted batch.
        iterator = self._scan(context, scope, before=before, previous=previous, extras=extras, operation=operation)
        while True:
            with self.derived.read_session():
                batch = next(iterator, None)
            if batch is None:
                return
            yield batch

    def _scan(self, context, scope, *, before=None, previous=None, extras=None, operation=None):
        """Bounded raw batches; callers may persist each batch and resume its key."""
        if context["resolved_days"] and "timeline" not in context["capabilities"]:
            raise AppError("capability_unavailable", details={"required_capabilities": ["timeline"],
                "enabled_capabilities": context["capabilities"], "state": "not_enabled"})
        stats = dict(previous) if previous else coverage([])
        stats["reasons"] = list(stats["reasons"])
        directory = operation in {"sessions.list", "sessions.get", "sessions.turns"}
        relations = operation == "sessions.timeline" and (extras or {}).get("fields") == "relations"
        # Keyword matches still need the full input references, beyond previews.
        compact = (directory or relations) and not (extras or {}).get("q")
        while True:
            batch = read_records(self.raw, context, limit=100, before_ingest_seq=before)
            if not batch:
                stats["selected"] = None if stats["pending"] else sum(stats[k] for k in ("parsed", "partial", "unavailable"))
                yield [], stats, before, True
                break
            entries, duplicates = [], {}
            annotations = self.artifacts.annotations_at([r["step_id"] for r in batch], context["annotation_revision"])
            for record in batch:
                stats["scanned"] += 1
                row, predicate, normalized, generation = self.reads.project(record, context, True,
                    annotation=annotations[record["step_id"]], membership=False)
                item = self.entity(record, context, compact=True) if compact else self.entity(record, context)
                if compact and item is not None:
                    # An unresolved subagent still needs its membership and classification.
                    if relations and "edge_types" in item and RELATION_TYPES.isdisjoint(item["edge_types"]):
                        item = item | {"step_id": record["step_id"], "edges": []}
                    elif relations or "calls" not in item or "turn_ordinal" not in item:
                        # Read the evidence for actual relations and any missing legacy fields.
                        item = self.entity(record, context)
                if item is None:
                    # No false zero: unavailable membership may affect every predicate.
                    stats["pending"] += 1
                    stats.update(selected=None, complete=False)
                    if "derived_pending" not in stats["reasons"]:
                        stats["reasons"].append("derived_pending")
                    continue
                row = summary_membership(row, item)
                predicate.update(row)
                from ccwa.query.thread_scope import predicate_membership
                predicate_membership(predicate, item)
                if extras and extras.get("turn_id") and row["turn_id"] != extras["turn_id"]:
                    continue
                if matches(predicate, scope, str(self.raw.catalog.source_id)):
                    count = coverage([row])
                    for name in ("parsed", "partial", "unavailable", "pending"):
                        stats[name] += count[name]
                    stats["complete"] = stats["complete"] and count["complete"]
                    stats["reasons"] = sorted(set(stats["reasons"] + count["reasons"]))
                    # Query state retains no full protocol/history or raw headers.
                    entry = {"row": row, "timeline": item, "record": {"day": record["day"]},
                             "termination": normalized["response"]["termination"]["reason"]}
                    if extras and extras.get("q"):
                        entry["keyword_match"] = self.keyword(record, generation, item, extras["q"])
                    if directory:
                        # Directory jobs do not need cumulative result histories.
                        entry["timeline"] = {key: item[key] for key in
                            ("turn", "turn_ordinal", "input_preview", "preview_basis")}
                        entry["timeline"]["calls"] = [{"tool_call_id": c["tool_call_id"]} for c in item["calls"]]
                    elif operation == "tools.get":
                        target = extras["_call"]
                        calls = [c for c in item["calls"] if c["tool_call_id"] == target]
                        results = [r for r in item["results"] if target in r["paired_tool_call_ids"]]
                        if not calls and not results:
                            continue
                        entry["timeline"] = {"calls": calls, "results": results, "history_only": []}
                    elif relations:
                        entry["timeline"] = {key: item[key] for key in ("step_id", "edges", "classification", "membership")}
                    elif operation == "steps.list" and (extras or {}).get("fields") == "changes":
                        entry["timeline"] = {"changes": item["changes"]}
                    elif operation == "steps.list" and (extras or {}).get("fields") == "timing":
                        entry["timeline"] = {"timing": item["timing"],
                            "calls": [{k: c[k] for k in ("step_id", "result_occurrences", "parameters_ready_at")} for c in item["calls"]],
                            "results": [{k: r[k] for k in ("occurrence_id", "first_seen", "duplicate_of")}
                                        for r in item["results"] if r["duplicate_of"] is None]}
                    elif operation == "tools.list" and (extras or {}).get("group_by") == "tool":
                        entry["timeline"] = {
                            "calls": [{k: c.get(k) for k in ("tool_call_id", "name", "namespace", "state")} for c in item["calls"]],
                            "results": list(grouped_results(item["results"], duplicates)), "history_only": item["history_only"]}
                    entries.append(entry)
            before = batch[-1]["ingest_seq"]
            yield entries, dict(stats), before, False

    def keyword(self, record, generation, item, query):
        needle = query.casefold()
        for ref in item.get("input_refs", ()):
            offset, tail, total = 0, "", ref["unicode_chars"]
            while offset < total:
                part = self.derived.read_content(DayRef(record["source_id"], record["day"]), ref["read_ref"],
                    generation, offset, min(4096, total-offset))["text"]
                folded = tail + part.casefold()
                if needle in folded:
                    return True
                tail, offset = folded[-len(needle):], offset+len(part)
        return False

    def collect(self, context, scope, extras=None, *, operation=None):
        entries, stats = [], coverage([])
        for batch, stats, _, _ in self.scan(context, scope, extras=extras, operation=operation):
            entries.extend(batch)
        return entries, stats

    def read(self, operation, arguments):
        context, scope, page, extras, path, position = self.context(operation, arguments)
        if self.jobs and (position.get("job") or self.jobs.should_defer(context)):
            return self.jobs.read(operation, context, scope, page, extras, path, position)
        entries, stats = self.collect(context, scope, extras, operation=operation)
        items, project = self.prepare(operation, context, scope, extras, path, entries, stats)
        return self.page(operation, context, scope, page, extras, path, position["offset"], items, project, stats)

    def prepare(self, operation, context, scope, extras, path, entries, stats):
        if operation == "sessions.list":
            counts = extras.get("fields") == "counts"
            items = self.sessions(entries, counts=counts)
            if extras.get("q"):
                found = {e["row"]["session_id"] for e in entries if e.get("keyword_match")}
                items = [item for item in items if item["session_id"] in found]
            if extras.get("order") == "recent_input":
                items.sort(key=lambda item: (item["last_input_at"] or "", item["session_id"]), reverse=True)
            def project(selected):
                return {"fields": "counts", "items": selected} if counts else {"items": selected}
        elif operation in {"sessions.get", "sessions.turns"}:
            summaries = self.sessions(entries)
            if not summaries:
                raise AppError("not_found")
            items = self.turns(entries)
            if operation == "sessions.turns":
                project = lambda selected: {"items": selected}
            else:
                # Both kinds consume the same frozen page budget. Totals remain
                # in session.turn_count / coverage.unresolved_turn_steps.
                items += [e["row"]["step_id"] for e in entries if not e["timeline"]["turn"]]
                project = lambda selected: {"session": summaries[0],
                    "turns": [item for item in selected if isinstance(item, dict)],
                    "unresolved_step_ids": [item for item in selected if isinstance(item, str)]}
        elif operation == "sessions.timeline":
            if not entries:
                raise AppError("not_found")
            if extras.get("fields") == "relations":
                items = subagent_relations(entries)
                return items, lambda selected: {"fields": "relations", "items": selected,
                    "recorded_only": True, "total_items": len(items)}
            items = [e["timeline"] | {"node": e["timeline"]["node"] | {
                "ingest_seq": e["row"]["ingest_seq"],
                "input_preview": e["timeline"].get("input_preview"),
                "preview_basis": e["timeline"].get("preview_basis", "unavailable")}}
                for e in entries]
            def timeline_order(item):
                start = item["node"]["started_at"] or {}
                return (start.get("utc_us") or 0, start.get("run_id") or "",
                    start.get("mono_ns") if start.get("mono_ns") is not None else -1, item["step_id"])
            items.sort(key=timeline_order)
            project = lambda selected: graph_page(items, selected, total=len(items))
        elif operation in {"tools.list", "tools.get"}:
            calls, results = self.calls(entries, context, links=not (operation == "tools.list" and extras.get("group_by") == "tool"))
            if scope.tool:
                calls = [c for c in calls if c["name"] == scope.tool]
            if operation == "tools.list":
                items = self.aggregates(calls, results, entries, stats) if extras.get("group_by", "none") == "tool" else calls
                from ccwa.query.tool_preview import call_page
                by_id = {r["occurrence_id"]: r for r in results}
                project = lambda selected: {"items": selected} if extras.get("group_by") == "tool" else {
                    "items": [call_page(c, [by_id[rid] for rid in c["result_occurrences"] if rid in by_id][:1]) for c in selected]}
            else:
                call = next((c for c in calls if c["tool_call_id"] == path.get("id")), None)
                if call is None:
                    raise AppError("not_found")
                occurrences = set(call["result_occurrences"])
                items = [r for r in results if r["occurrence_id"] in occurrences]
                from ccwa.query.tool_preview import detail, distinct_results
                if extras.get("occurrences", "distinct") == "distinct":
                    items = distinct_results(items)
                def project(selected, budget=0):
                    linked = [r | {"read_link": self.part_link(r["step_id"], r["content_ref"], context["snapshot_id"])}
                              for r in selected]
                    return detail(self, context, call, linked, self.gap, budget)
        elif operation == "steps.list" and extras.get("fields") in {"timing", "changes"}:
            items = entries
            if extras["fields"] == "changes":
                project = lambda selected: changes_table([e["timeline"]["changes"] for e in selected])
            else:
                calls = [c for e in entries for c in e["timeline"]["calls"]]
                results = [r for e in entries for r in e["timeline"]["results"]]
                calls_by_step = defaultdict(list)
                for call in calls:
                    calls_by_step[call["step_id"]].append(call)
                results_by_id = {result["occurrence_id"]: result for result in results}
                def project(selected):
                    values = []
                    for entry in selected:
                        mine = calls_by_step[entry["row"]["step_id"]]
                        gaps = [self.gap(c, results_by_id[rid])["value_ms"] for c in mine
                                for rid in c["result_occurrences"] if rid in results_by_id
                                and results_by_id[rid]["duplicate_of"] is None]
                        values.append((entry["row"], entry["timeline"], gaps))
                    return timing_table(values)
        else:
            raise AppError("unknown_operation")
        return items, project

    def page(self, operation, context, scope, page, extras, path, offset, items, project, stats):
        value, _ = self.page_slice(operation, context, scope, page, extras, path, offset, items, project, stats)
        return value

    def page_slice(self, operation, context, scope, page, extras, path, offset, items, project, stats, *, job_link=None):
        args = operation, context, scope, page, extras, path, offset, items, project, stats, job_link
        if operation == "tools.get":
            # Trial page sizes revisit the same inputs. Release readers before
            # persisting the page or waiting for another job checkpoint.
            with self.raw.catalog.location_reader(), self.derived.read_session():
                return self._page(*args)
        return self._page(*args)

    def _page(self, operation, context, scope, page, extras, path, offset, items, project, stats, job_link):
        take = min(page.limit, len(items)-offset)
        if take < 0:
            raise AppError("cursor_mismatch")
        low, high, accepted = (1 if take else 0), take, None
        while True:
            end = offset+take
            link = job_link if end < len(items) else None
            if end < len(items) and link is None:
                budget = {key: getattr(page, key) for key in ("limit", "max_bytes", "view", "format")}
                cursor = self.cursors.encode(operation, context["snapshot_id"], {"offset": end, "options": extras},
                    params={"scope": scope.to_dict(), "options": extras, "path": path},
                    expires_at=context["expires_at"]/1_000_000, budget=budget)
                route = "/api/steps" if operation == "steps.list" else "/api/tool-calls" if operation.startswith("tools.") else "/api/sessions"
                if path.get("id"):
                    route += "/"+quote(path["id"], safe="")
                    if operation in {"sessions.turns", "sessions.timeline"}:
                        route += "/"+operation.split(".")[1]
                link = route+"?"+urlencode({"cursor": cursor})
            if operation == "tools.get":
                from ccwa.query.tool_preview import detail_page
                output = detail_page(project, items[offset:end], page.max_bytes,
                    lambda data, parts: ReadService.envelope(data, context, stats, link, parts))
            else:
                output = ReadService.envelope(project(items[offset:end]), context, stats, link)
            if len(canonical(output)) <= page.max_bytes:
                accepted, low = (output, end), take+1
            else:
                high = take-1
            if low > high:
                if accepted is not None:
                    return accepted
                raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_page_budget"})
            take = (low+high)//2

    @staticmethod
    def sessions(entries, *, counts=False):
        grouped = defaultdict(list)
        for entry in entries:
            sid = entry["row"]["session_id"]
            if sid:
                grouped[sid].append(entry)
        result = []
        for sid, values in grouped.items():
            values.sort(key=lambda e: (e["row"]["started_at"], e["row"]["step_id"]))
            rows = [e["row"] for e in values]
            first, last = rows[0], rows[-1]
            previews = [e for e in values if e["timeline"]["input_preview"]]
            actors = {r["actor_id"] for r in rows if r["actor_id"]}
            if counts:
                detail = {"actor_id_count": len(actors), "subagent_step_count": sum(r["kind"] == "subagent" for r in rows)}
            else:
                detail = {"input_preview": previews[0]["timeline"]["input_preview"] if previews else None,
                    "preview_step_id": previews[0]["row"]["step_id"] if previews else None,
                    "last_input_preview": previews[-1]["timeline"]["input_preview"] if previews else None,
                    "preview_basis": previews[0]["timeline"]["preview_basis"] if previews else "unavailable",
                    "actors": sorted(actors)}
            result.append({"session_id": sid, "source_id": first["source_id"], "client": first["client"],
                "client_session_id": first["client_session_id"], "first_seen_at": first["started_at"], "last_seen_at": last["started_at"],
                **detail,
                "last_input_at": previews[-1]["row"]["started_at"] if previews else None,
                "step_count": len(rows), "turn_count": len({r["turn_id"] for r in rows if r["turn_id"]}),
                "tool_count": sum(len(e["timeline"]["calls"]) for e in values),
                "error_count": sum(r["status"] in {"upstream_error", "network_error"} for r in rows),
                "membership_state": "computed",
                "coverage": {"days": sorted({e["record"]["day"] for e in values}),
                    "unresolved_turn_steps": sum(r["turn_id"] is None for r in rows)}})
        return sorted(result, key=lambda s: (s["last_seen_at"], s["session_id"]), reverse=True)

    @staticmethod
    def turns(entries):
        selected = {e["row"]["step_id"]: e for e in entries}
        turns = {}
        for entry in reversed(entries):
            turn = entry["timeline"]["turn"]
            if turn and turn["turn_id"] not in turns:
                members = sorted((e for e in entries if e["timeline"]["turn"] and
                    e["timeline"]["turn"]["turn_id"] == turn["turn_id"]), key=lambda e: e["timeline"]["turn_ordinal"])
                ids = [e["row"]["step_id"] for e in members]
                last = selected[ids[-1]]["termination"]
                preview = next((e for e in members if e["timeline"].get("preview_basis") == "new_input"
                                and e["timeline"].get("input_preview") is not None), None)
                if preview is None and turn.get("input_refs"):
                    preview = next((e for e in members if e["timeline"].get("input_preview") is not None), None)
                turns[turn["turn_id"]] = turn | {"step_ids": ids,
                    "ordinal": len(turns)+1,
                    "input_preview": preview["timeline"]["input_preview"] if preview else None,
                    "preview_basis": preview["timeline"].get("preview_basis", "unavailable") if preview else "unavailable",
                    "preview_step_id": preview["row"]["step_id"] if preview else None,
                    "tool_call_ids": [c["tool_call_id"] for sid in ids for c in selected[sid]["timeline"]["calls"]],
                    "last_termination": last}
        return list(turns.values())

    @staticmethod
    def part_link(step_id, ref, snapshot, *, offset=0):
        return f"/api/steps/{step_id}/parts/{quote(ref['part_id'], safe='')}?"+urlencode(
            {"field": ref["field"], "snapshot_id": snapshot, "offset_chars": offset})

    def calls(self, entries, context, *, links=True):
        results = [r for e in entries for r in e["timeline"]["results"]]
        results.sort(key=result_order)
        if not links:
            return [c for e in entries for c in e["timeline"]["calls"]], results
        visible = {r["occurrence_id"] for r in results}
        calls = [c | {"namespace": c.get("namespace"),
                      "input_link": self.part_link(c["step_id"], c["input_ref"], context["snapshot_id"]),
                      "visible_result_count": len(visible & set(c["result_occurrences"]))}
                 for e in entries for c in e["timeline"]["calls"]]
        return calls, results

    @staticmethod
    def gap(call, result):
        first = TimePoint(**call["parameters_ready_at"]) if call["parameters_ready_at"] else None
        second = TimePoint(**result["first_seen"]) if result["first_seen"] else None
        return to_dict(difference(first, second, "result_request_seen_minus_parameters_complete"))

    @staticmethod
    def aggregates(calls, results, entries, stats):
        grouped = defaultdict(list)
        for call in calls:
            grouped[call["name"], call["namespace"]].append(call)
        history = [h for e in entries for h in e["timeline"]["history_only"]]
        for item in history:
            grouped.setdefault((item.get("name"), item.get("namespace")), [])
        owner = {c["tool_call_id"]: key for key, values in grouped.items() for c in values}
        paired_groups, first_results = defaultdict(list), {}
        ambiguous = set()
        for result in results:
            if result["pairing_state"] == "ambiguous":
                ambiguous.update(result["candidate_tool_call_ids"])
            keys = set()
            for cid in result["paired_tool_call_ids"]:
                if cid in owner:
                    keys.add(owner[cid])
                    first_results.setdefault(cid, result)
            for key in keys:
                paired_groups[key].append(result)
        output = []
        for (name, namespace), items in sorted(grouped.items(), key=lambda pair: tuple(v or "" for v in pair[0])):
            ids = {c["tool_call_id"] for c in items}
            paired = paired_groups[name, namespace]
            sizes = []
            for call in items:
                first = first_results.get(call["tool_call_id"])
                if first:
                    sizes.append(first["content_ref"]["utf8_bytes"])
            output.append({"name": name, "namespace": namespace, "observed_calls": len(items),
                "history_only_calls": sum(h.get("name") == name and h.get("namespace") == namespace for h in history),
                "paired_calls": sum(c["state"] == "paired" for c in items), "pending_calls": sum(c["state"] == "pending" for c in items),
                "ambiguous_calls": len(ids & ambiguous),
                "reported_error_results": sum(r.get("occurrences", 1) for r in paired if r["error_marker"] == "reported_error"),
                "result_occurrences": sum(r.get("occurrences", 1) for r in paired),
                "distinct_results": sum(r["duplicate_of"] is None for r in paired),
                "result_bytes": {"sum": sum(sizes) if sizes else None, "mean": sum(sizes)/len(sizes) if sizes else None,
                                 "max": max(sizes) if sizes else None},
                "sample_calls": [c["tool_call_id"] for c in items[:3]], "coverage": stats})
        return output
