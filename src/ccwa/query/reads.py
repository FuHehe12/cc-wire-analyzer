# feature_ids: APP-04, APP-05, PRO-05, SEQ-05, NFR-11
"""Frozen queries shared by HTTP, CLI and the desktop adapter."""
import asyncio
from dataclasses import replace
from datetime import date, datetime, timezone, timedelta
import time
from urllib.parse import quote, urlencode

from ccwa.core.text_boundary import page_text
from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef, decode_step_id
from ccwa.core.scope import Scope, PageRequest, parse_scope_page, parse_timestamp
from ccwa.query.cursors import Cursors, canonical
from ccwa.query.filtering import matches, coverage
from ccwa.query.projections import summary, descriptors, part_index, source_page, SOURCE_PREVIEW
from ccwa.store.read_session import FactReadSession, read_records


def restored_scope(data):
    fields = dict(data)
    for name in ("since", "until"):
        if fields[name] is not None:
            fields[name] = parse_timestamp(fields[name], name)
    for name in ("client", "protocol", "provider", "model", "kind", "status"):
        fields[name] = tuple(fields[name])
    return Scope(**fields)


class ReadService:
    def __init__(self, raw, derived, artifacts, *, jobs=None):
        self.raw, self.derived, self.artifacts = raw, derived, artifacts
        self.cursors = Cursors()
        # The reciprocal adapter uses this instance, avoiding constructor cycles.
        from ccwa.query.timeline_service import TimelineService
        self.timeline = TimelineService(raw, derived, artifacts, reads=self, jobs=jobs)
        from ccwa.query.thread_service import ThreadService
        self.threads = ThreadService(self)

    def narrow_context(self, context, arguments):
        from ccwa.query.thread_scope import narrow_context
        return narrow_context(self, context, arguments)

    async def execute(self, operation, arguments):
        from ccwa.query.prepared_reads import execute_prepared
        manager = self.timeline.jobs.manager if self.timeline.jobs else None
        return await execute_prepared(self.read, operation, arguments, manager)

    def context(self, operation, arguments):
        arguments = dict(arguments)
        path = arguments.pop("_context", {}).get("path", {})
        extras = {name: arguments.pop(name) for name in ("fields", "field", "offset_chars", "length_chars") if name in arguments}
        value = self.cursors.decode(arguments["cursor"], operation) if arguments.get("cursor") else None
        if value:
            context = self.derived.get_snapshot(value["s"])
            scope = restored_scope(context["scope"])
            options = value["p"]["options"]
            budget = value["b"]
            for name, item in arguments.items():
                if name == "cursor":
                    continue
                expected = value["s"] if name == "snapshot_id" else budget.get(name, context["scope"].get(name))
                if item != expected:
                    raise AppError("cursor_mismatch", details={"field": name})
            if any(options.get(name) != item for name, item in extras.items()):
                raise AppError("cursor_mismatch")
            page = PageRequest(**budget, cursor=arguments["cursor"], snapshot_id=value["s"])
            self.cursors.verify(value, {"scope": scope.to_dict(), "options": options, "path": path}, budget)
            return context, scope, page, options, value["p"], path
        if arguments.get("snapshot_id"):
            context = self.derived.get_snapshot(arguments["snapshot_id"])
            context = self.narrow_context(context, arguments)
            scope = restored_scope(context["scope"])
            for name, item in arguments.items():
                if name in context["scope"] and item != context["scope"][name]:
                    raise AppError("cursor_mismatch", details={"field": name})
            _, page = parse_scope_page({name: item for name, item in arguments.items()
                if name not in context["scope"]}, now=datetime.now(timezone.utc), default_range="object")
        else:
            if path.get("id") and "source" not in arguments:
                arguments["source"] = str(decode_step_id(path["id"]).source_id)
            scope, page = parse_scope_page(arguments, now=datetime.now(timezone.utc),
                default_range="recent" if operation == "steps.list" else "object")
            days = self.resolve_days(scope)
            if path.get("id"):
                object_day, _ = self.raw.catalog.locate(decode_step_id(path["id"]))
                days = [day for day in days if day == object_day]
            context = self.derived.freeze(scope.to_dict(), operation, "ingest_seq_desc", days,
                session_id=scope.session, exclude_session=scope.exclude_session)
        return context, scope, page, extras, {"last": None, "stats": coverage([]), "options": extras}, path

    def resolve_days(self, scope):
        sources = self.raw.get_sources()
        local = str(self.raw.catalog.source_id)
        chosen = local if scope.source == "local" else scope.source
        if chosen != "all" and not any(item["source_id"] == chosen for item in sources):
            raise AppError("not_found", details={"field": "source"})
        # Capture-day names may use the source's timezone. One-day margins prune
        # remote history safely; exact timestamp filtering still happens on rows.
        lower = (scope.since.date()-timedelta(days=1)).isoformat() if scope.since and scope.since.date() > date.min else None
        upper = (scope.until.date()+timedelta(days=1)).isoformat() if scope.until and scope.until.date() < date.max else None
        return [DayRef(item["source_id"], item["day"]) for item in self.raw.get_days()
                if item["state"] == "ready" and (chosen == "all" or chosen == item["source_id"])
                and (lower is None or item["day"] >= lower) and (upper is None or item["day"] <= upper)]

    def normalized(self, record, context, compact=False):
        ref = next((item["generation_ref"] for item in context["cache_generation"]
                    if item["source_id"] == record["source_id"] and item["day"] == record["day"]), None)
        if ref is None:
            return None, None
        try:
            if compact:
                from ccwa.store.query_projection import protocol_summary
                return protocol_summary(self.derived, DayRef(record["source_id"], record["day"]), record["step_id"], ref), ref
            value = self.derived.read_entity(DayRef(record["source_id"], record["day"]), "protocol", record["step_id"], ref)
            return value["normalized"], ref
        except AppError as error:
            if error.code != "not_found":
                raise
            return None, ref

    def project(self, record, context, compact=False, *, annotation=None, membership=True):
        normalized, ref = self.normalized(record, context, compact)
        if annotation is None:
            annotation = self.artifacts.get_annotation(record["step_id"], as_of_revision=context["annotation_revision"])
        row = summary(record, normalized, annotation)
        timeline = None
        if membership and "timeline" in context.get("capabilities", ()):
            from ccwa.query.timeline_projection import summary_membership
            timeline = self.timeline.entity(record, context, compact=compact)
            row = summary_membership(row, timeline)
        predicate = dict(row, started_utc_us=record["started_utc_us"],
            tool_names=[part["payload"].get("name") for part in normalized["parts"]
                        if part["kind"] == "tool_call"] if normalized else [])
        from ccwa.query.thread_scope import predicate_membership
        return row, predicate_membership(predicate, timeline), normalized, ref

    @staticmethod
    def envelope(data, context, stats, next_page=None, parts=()):
        return {"data": data, "coverage": stats, "truncated": next_page is not None or bool(parts),
                "next": {"page": next_page, "parts": list(parts)}, "as_of": context["as_of"],
                "snapshot_id": context["snapshot_id"]}

    def cursor_link(self, operation, context, scope, page, extras, path, position):
        budget = {name: getattr(page, name) for name in ("limit", "max_bytes", "view", "format")}
        token = self.cursors.encode(operation, context["snapshot_id"], position | {"options": extras},
            params={"scope": scope.to_dict(), "options": extras, "path": path},
            expires_at=context["expires_at"]/1_000_000, budget=budget)
        route = "/api/steps"
        if operation == "steps.part":
            route += f"/{path['id']}/parts/{quote(path['part'], safe='')}"
        return route+"?"+urlencode({"cursor": token})

    def read(self, operation, arguments):
        with self.derived.read_session():
            return self._read(operation, arguments)

    def _read(self, operation, arguments):
        if operation.startswith("threads."):
            return self.threads.read(operation, arguments)
        if operation.startswith(("sessions.", "tools.")):
            return self.timeline.read(operation, arguments)
        fields = arguments.get("fields", "summary")
        if operation == "steps.list" and arguments.get("cursor"):
            # Both adapters share the signer; cursor options select the same DTO.
            cursor = self.cursors.decode(arguments["cursor"], operation)
            fields = cursor["p"]["options"].get("fields", "summary")
        if operation == "steps.list" and fields in {"timing", "changes"}:
            return self.timeline.read(operation, arguments)
        context, scope, page, extras, position, path = self.context(operation, arguments)
        if any((scope.session, scope.exclude_session, scope.client_session_id, scope.thread_id, scope.kind)) and context["resolved_days"] and "timeline" not in context["capabilities"]:
            raise AppError("capability_unavailable", details={"required_capabilities": ["timeline"],
                "enabled_capabilities": context["capabilities"], "state": "not_enabled"})
        if operation == "steps.list":
            return self.list_steps(context, scope, page, extras, position, path)
        key = decode_step_id(path["id"])
        record = self.raw.project_at(key, context)
        row, predicate, normalized, generation = self.project(record, context)
        if not matches(predicate, scope, str(self.raw.catalog.source_id)):
            raise AppError("not_found")
        stats = coverage([row])
        if operation == "steps.get":
            from ccwa.query.special_projection import security_projection
            data = {"step": row, "parts": self.descriptors(record, normalized, generation, context) if normalized else [],
                "special": security_projection(path["id"], normalized, context["snapshot_id"]),
                "pending": normalized is None,
                "raw_links": {direction: f"/api/steps/{path['id']}/raw?"+urlencode({"direction": direction, "snapshot_id": context["snapshot_id"]})
                              for direction in ("request", "response")}}
        elif operation in ("steps.request", "steps.response"):
            direction = operation.split(".")[1]
            data = {"step_id": path["id"], "direction": direction,
                    "parts": self.descriptors(record, normalized, generation, context, direction=direction) if normalized else []}
        elif operation == "steps.part":
            return self.read_part(context, scope, page, extras, position, path, record, normalized, generation, stats)
        else:
            raise AppError("unknown_operation")
        return self.outline_page(operation, data, record, normalized, generation, context, scope, page, extras, position, path, stats)

    def descriptors(self, record, normalized, generation, context, *, direction=None):
        item = self.timeline.entity(record, context) if "timeline" in context["capabilities"] else None
        new_input_ids = item["context"]["new_input_part_ids"] if item else ()
        rows = descriptors(record["step_id"], normalized, context["snapshot_id"], direction=direction,
            new_input_ids=new_input_ids)
        # Recorded positions remain explicit even when the reading entry puts
        # new input/response ahead of long history and small model parameters.
        def priority(row):
            return (0 if row["is_new_input"] else 1 if row["direction"] == "response" else
                    2 if row["role"] == "user" else 4 if row["group"] in {"parameters", "tools"} else 3,
                    -(row["message_index"] or 0) if row["role"] == "user" else 0)
        return sorted(rows, key=priority)

    def outline_page(self, operation, data, record, normalized, generation, context, scope, page, extras, position, path, stats):
        rows, offset = data["parts"], position.get("part_offset", 0)
        if type(offset) is not int or not 0 <= offset <= len(rows):
            raise AppError("cursor_mismatch")
        selected = [dict(row) for row in rows[offset:offset+page.limit]]
        indexed = {(item["ref"]["part_id"], item["ref"]["field"]): item for item in part_index(normalized)} if normalized else {}
        day = DayRef(record["source_id"], record["day"])
        for row in selected:
            item = indexed[row["part_id"], row["field"]]
            if row["kind"] == "media" or row["visibility"] in {"encrypted", "redacted", "signature"}:
                continue
            ref = item["ref"]
            length = min(160, ref["unicode_chars"]) if ref["unicode_chars"] is not None else None
            row["preview"] = self.derived.read_content(day, ref["read_ref"], generation, 0, length)["text"][:160]
        while True:
            end, link = offset+len(selected), None
            if end < len(rows):
                budget = {name: getattr(page, name) for name in ("limit", "max_bytes", "view", "format")}
                token = self.cursors.encode(operation, context["snapshot_id"], {"part_offset": end, "options": extras},
                    params={"scope": scope.to_dict(), "options": extras, "path": path},
                    expires_at=context["expires_at"]/1_000_000, budget=budget)
                route = f"/api/steps/{path['id']}" + ("" if operation == "steps.get" else "/"+operation.split(".")[1])
                link = route+"?"+urlencode({"cursor": token})
            result = self.envelope(data | {"parts": selected}, context, stats, link)
            if len(canonical(result)) <= page.max_bytes:
                return result
            # Keep the original part order and totals. Before dropping parts,
            # shorten only the source preview; steps.part exposes every location.
            if page.view != "full" and any(len(row["source_refs"]) > SOURCE_PREVIEW for row in selected):
                for row in selected:
                    if len(row["source_refs"]) > SOURCE_PREVIEW:
                        row["source_refs"] = row["source_refs"][:SOURCE_PREVIEW]
                        row["source_refs_truncated"] = True
                continue
            if len(selected) <= 1:
                raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_outline_budget"})
            selected = selected[:len(selected)//2]


    def list_steps(self, context, scope, page, extras, position, path):
        before, stats, items = position["last"], dict(position["stats"]), []
        stats["reasons"] = list(stats["reasons"])
        deadline = time.monotonic()+.1
        finished = False
        with FactReadSession(self.raw) as facts:
            while len(items) < page.limit:
                batch_size = min(32, page.limit-len(items)+1)
                records = read_records(self.raw, context, limit=batch_size, before_ingest_seq=before, facts=facts)
                if not records:
                    finished = True
                    break
                # A slow fetch can exhaust the time slice before the first row.
                # Finish a known small tail, but never start another batch after the deadline.
                small_tail = len(records) < batch_size and len(records) <= 8
                annotations = self.artifacts.annotations_at([r["step_id"] for r in records], context["annotation_revision"])
                for record in records:
                    row, predicate, normalized, _ = self.project(record, context, compact=True,
                        annotation=annotations[record["step_id"]])
                    needs_parse = any(getattr(scope, field) for field in ("protocol", "provider", "model", "kind", "tool"))
                    from ccwa.query.discovery_facets import match_state
                    unknown = (needs_parse and normalized is None) or (
                        bool(scope.thread_id) and match_state(predicate, scope, str(self.raw.catalog.source_id), normalized) is None)
                    matched = matches(predicate, scope, str(self.raw.catalog.source_id))
                    if matched:
                        candidate = self.envelope({"items": items+[row]}, context, stats,
                            self.cursor_link("steps.list", context, scope, page, extras, path,
                                {"last": record["ingest_seq"], "stats": stats}))
                        if len(canonical(candidate)) > page.max_bytes:
                            if not items:
                                raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_page_budget"})
                            stats["selected"] = None
                            stats["complete"] = False
                            if "scan_pending" not in stats["reasons"]:
                                stats["reasons"].append("scan_pending")
                            return self.envelope({"items": items}, context, stats,
                                self.cursor_link("steps.list", context, scope, page, extras, path, {"last": before, "stats": stats}))
                        items.append(row)
                        count = coverage([row])
                        for field in ("parsed", "partial", "pending", "unavailable"):
                            stats[field] += count[field]
                    elif unknown:
                        stats["pending"] += 1
                        if "filter_unknown" not in stats["reasons"]:
                            stats["reasons"].append("filter_unknown")
                    stats["scanned"] += 1
                    before = record["ingest_seq"]
                    if len(items) >= page.limit or (not small_tail and time.monotonic() >= deadline):
                        break
                if len(records) < batch_size and before == records[-1]["ingest_seq"]:
                    finished = True
                    break
                if time.monotonic() >= deadline:
                    break
            if not finished:
                finished = not read_records(self.raw, context, limit=1, before_ingest_seq=before, facts=facts)
        stats["selected"] = sum(stats[field] for field in ("parsed", "partial", "pending", "unavailable")) if finished and "filter_unknown" not in stats["reasons"] else None
        stats["complete"] = finished and not any(stats[field] for field in ("partial", "pending", "unavailable"))
        if not finished and "scan_pending" not in stats["reasons"]:
            stats["reasons"].append("scan_pending")
        elif finished and "scan_pending" in stats["reasons"]:
            stats["reasons"].remove("scan_pending")
        link = None if finished else self.cursor_link("steps.list", context, scope, page, extras, path, {"last": before, "stats": stats})
        return self.envelope({"items": items}, context, stats, link)

    def read_part(self, context, scope, page, extras, position, path, record, normalized, generation, stats):
        if normalized is None:
            raise AppError("capability_unavailable", details={"state": "building"})
        candidates = [item for item in part_index(normalized) if item["ref"]["part_id"] == path["part"]
                      and ("field" not in extras or item["ref"]["field"] == extras["field"])]
        if not candidates:
            raise AppError("not_found")
        if len(candidates) != 1:
            raise AppError("bad_parameter", details={"field": "field", "reason": "ambiguous_part_field"})
        item = candidates[0]
        total = item["ref"]["unicode_chars"]
        origins = item["part"]["source_refs"]
        # A source continuation returns coordinates only. It never replays text
        # or changes the character offset of a separate next.parts link.
        start = position.get("source_offset", 0)
        offset = total if start else extras.get("offset_chars", 0)
        # Estimate an initial batch for long metadata lists. The serialized
        # envelope below (including the signed link) is the actual byte limit.
        take = max(1, page.max_bytes//128) if start or page.view == "full" else SOURCE_PREVIEW
        take = min(take, len(origins)-start)
        length = min(extras.get("length_chars", 65536), max(0, total-offset))
        if offset > total:
            raise AppError("range_invalid")
        while True:
            content = self.derived.read_content(DayRef(record["source_id"], record["day"]), item["ref"]["read_ref"], generation, offset, min(total-offset, length+1))
            content["text"] = page_text(content["text"], length, complete=offset+len(content["text"]) == total)
            next_offset = offset+len(content["text"])
            link = f"/api/steps/{path['id']}/parts/{quote(path['part'], safe='')}?"+urlencode({"field": item["ref"]["field"],
                "snapshot_id": context["snapshot_id"], "offset_chars": next_offset,
                "max_bytes": page.max_bytes, "view": page.view}) if next_offset < total else None
            more = self.cursor_link("steps.part", context, scope, page, extras, path,
                {"source_offset": start+take}) if start+take < len(origins) else None
            data = {"part_id": path["part"], "field": item["ref"]["field"], "offset_chars": offset,
                "text": content["text"], "total_chars": content["total_chars"], "is_last": next_offset == total,
                "content_hash": content["content_hash"], **source_page(origins, start, take),
                "source_refs_offset": start, "source_refs_next": more}
            result = self.envelope(data, context, stats, parts=[link] if link else [])
            if len(canonical(result)) <= page.max_bytes:
                return result
            if take > 1 and (start or take > SOURCE_PREVIEW or take < len(origins) or length <= 1):
                take //= 2
                continue
            if length <= 1:
                raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_part_budget"})
            length //= 2
