# feature_ids: APP-04, TOOL-01, TOOL-03, TOOL-04, TOOL-05, TOOL-07
"""Page budgets include JSON, cursors and continuation links."""
from ccwa.analysis.stats import empty_counts, USAGE
from ccwa.core.text_boundary import page_text
from ccwa.core.errors import AppError
from ccwa.query.cursors import canonical
from ccwa.query.projections import source_page


def result_page(service, operation, context, scope, page, options, path, position, run):
    if operation == "tools.result":
        return result_part(service, operation, context, scope, page, options, path, position, run)
    series, after = position.get("series", "items"), position.get("after", "")
    rows = service.cache.rows(run["id"], series, after=after, limit=page.limit+1)
    selected = rows[:page.limit]
    fragment, fragment_take = position.get("fragment", 0), None
    if fragment:
        selected = selected[:1]
    while True:
        links, items, fragment_more, fragment_end = [], [], False, 0
        for row in selected:
            item = dict(row["data"])
            if operation == "search.list" and "source_refs_total" not in item:
                # Older frozen searches stored the whole coordinate list per hit.
                item.update(source_page(item["source_refs"]))
            if operation == "unknowns.list" and series == "correlations":
                from ccwa.analysis.radar import association
                item = association(item, run["state"]["summary"])
            if operation == "compare.get" and series == "items" and item.get("kind") == "change" and (fragment or fragment_take):
                remaining = max(len(item["a_text"]), len(item["b_text"]))-fragment
                amount = min(remaining, fragment_take or remaining)
                fragment_end = fragment+amount
                fragment_more = fragment_end < max(len(item["a_text"]), len(item["b_text"]))
                for side in ("a", "b"):
                    original = item[side+"_text"]
                    start = item[side+"_start"]
                    item[side+"_text"] = original[fragment:fragment_end]
                    item[side+"_start"] = start+min(len(original), fragment)
                    item[side+"_end"] = start+min(len(original), fragment_end)
                item["operation"] = "insert" if not item["a_text"] else "delete" if not item["b_text"] else "replace"
            if operation in {"errors.list", "unknowns.list"} and series == "items":
                if operation == "errors.list":
                    item["parameter_distribution"] = [parameter(service, run["id"], item["group_id"], row["data"])
                        for row in service.cache.rows(run["id"], "detail/"+item["group_id"], limit=5)
                        if row["data"]["kind"] == "parameter"]
                shown = len(item.get("samples", []))+len(item.get("sample_step_ids", []))+len(item.get("session_ids", []))
                shown += len(item.get("parameter_distribution", []))
                omitted = service.cache.count(run["id"], "detail/"+item["group_id"]) > shown
                link = service.link(operation, context, scope, page, options, path,
                    position | {"series": "detail/"+item["group_id"], "after": ""}) if omitted else None
                item.update(details_link=link, coverage=run["state"]["coverage"])
                if link:
                    links.append(link)
            if operation == "errors.list" and series.startswith("detail/") and item["kind"] == "parameter":
                group_id = series.removeprefix("detail/")
                item = parameter(service, run["id"], group_id, item)
            if operation == "instructions.list" and series == "items":
                item["details_link"] = service.link(operation, context, scope, page, options, path,
                    position | {"series": "detail/"+item["group_id"], "after": ""})
                links.append(item["details_link"])
            items.append(item)
        summary = dict(run["state"]["summary"])
        if series != "items":
            data = {"series": series, "items": items}
        elif operation == "stats.get":
            if not summary:
                summary = {"totals": empty_counts(), "dimensions": options["group_by"],
                    "missing_counts": {key: 0 for key in options["group_by"]}, "denominators": {key: 0 for key in USAGE}}
            data = summary | {"groups": items}
        elif operation == "compare.get":
            data = summary | {"changes": [item for item in items if item["kind"] != "special_character"],
                              "special_characters": [item for item in items if item["kind"] == "special_character"],
                              "section_links": {"a": None, "b": None}}
            for side in ("a", "b"):
                if summary["sections"][side]:
                    section_link = service.link(operation, context, scope, page, options, path,
                        position | {"series": "sections_"+side, "after": ""})
                    data["section_links"][side] = section_link
                    links.append(section_link)
        elif operation == "search.list":
            data = {"items": items, "index_coverage": summary}
        elif operation == "instructions.list":
            from ccwa.query.instruction_sources import RULE_VERSION, LIMITATIONS
            data = {"items": items, "rules_version": RULE_VERSION, "limitations": LIMITATIONS, "exhaustive": False}
        elif operation == "unknowns.list":
            link = service.link(operation, context, scope, page, options, path,
                position | {"series": "correlations", "after": ""}) if service.cache.count(run["id"], "correlations") else None
            data = {"items": items, "correlations_link": link}
            if link:
                links.append(link)
        else:
            data = {"items": items}
        more = len(rows) > len(selected) or fragment_more
        next_position = position | {"after": selected[-1]["key"], "fragment": 0} if selected else position
        if fragment_more:
            next_position = position | {"fragment": fragment_end}
        link = service.link(operation, context, scope, page, options, path,
            next_position) if more and selected else None
        output = service.reads.envelope(data, context, run["state"]["coverage"], link, links)
        if len(canonical(output)) <= page.max_bytes:
            return output
        if len(selected) <= 1:
            if selected and operation == "compare.get" and selected[0]["data"].get("kind") == "change":
                item = selected[0]["data"]
                available = fragment_take or max(len(item["a_text"]), len(item["b_text"]))-fragment
                if available > 1:
                    fragment_take = available//2
                    continue
            raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_analysis_budget"})
        selected = selected[:len(selected)//2]


def parameter(service, run, group_id, item):
    totals = service.cache.value(run, "parameters/"+group_id, item["path"])
    group = service.cache.value(run, "items", group_id)
    return item | {"missing": group["count"]-totals["present"],
                   "common": totals["present"] == group["count"] and totals["distinct"] == 1}


def result_part(service, operation, context, scope, page, options, path, position, run):
    summary = run["state"]["summary"]
    metadata = summary["content"]
    if metadata.get("kind") == "binary_reference":
        return result_binary(service, operation, context, scope, page, options, path, position, run)
    total = metadata["total_chars"]
    offset = position.get("offset", options.get("offset_chars", 0))
    if type(offset) is not int or offset < 0 or offset > total:
        raise AppError("range_invalid")
    requested = options.get("length_chars", 65536)
    if type(requested) is not int or not 1 <= requested <= 1048576:
        raise AppError("range_invalid")
    length = min(requested, total-offset, 65536)
    while True:
        text = service.cache.texts(run["id"], "result", offset=offset, length=min(total-offset, length+1, 65536))
        text = page_text(text, length, complete=offset+len(text) == total)
        if length and not text:
            raise AppError("integrity_failed", details={"reason": "analysis_result_gap"})
        end = offset+len(text)
        link = service.link(operation, context, scope, page, options, path, position | {"offset": end}) if end < total else None
        data = {key: value for key, value in summary.items() if key != "content"}
        data["content"] = metadata | {"kind": "text", "offset_chars": offset, "text": text, "is_last": end == total}
        output = service.reads.envelope(data, context, run["state"]["coverage"], link)
        if len(canonical(output)) <= page.max_bytes:
            return output
        if length <= 1:
            raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_result_budget"})
        length //= 2


def result_binary(service, operation, context, scope, page, options, path, position, run):
    rows = service.cache.rows(run["id"], "result_media", after=position.get("after", ""), limit=page.limit+1)
    selected = rows[:page.limit]
    while True:
        link = service.link(operation, context, scope, page, options, path,
            position | {"after": selected[-1]["key"]}) if len(rows) > len(selected) else None
        summary = run["state"]["summary"]
        data = {key: value for key, value in summary.items() if key != "content"}
        metadata = summary["content"]
        data["content"] = {key: metadata[key] for key in ("kind", "part_id", "source_refs", "read_link", "content_hash")}
        data["content"]["media"] = [row["data"] for row in selected]
        output = service.reads.envelope(data, context, run["state"]["coverage"], link)
        if len(canonical(output)) <= page.max_bytes:
            return output
        if len(selected) <= 1:
            raise AppError("input_too_large", details={"field": "max_bytes", "reason": "minimum_result_budget"})
        selected = selected[:len(selected)//2]
