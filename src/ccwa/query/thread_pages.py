# feature_ids: SEQ-01, SEQ-02, SEQ-03, SEQ-04, APP-04
"""Small thread summaries and independently pageable relationship evidence."""
from collections import defaultdict
from urllib.parse import quote, urlencode

from ccwa.query.cursors import canonical

REFERENCE_LIMIT = 16
EVIDENCE_LIMIT = 4


def native_refs(entries):
    grouped = {}
    for entry in entries:
        for ref in entry["thread"]["native_refs"]:
            key = canonical({k: ref[k] for k in ("type", "value", "client", "source_id", "namespace", "confidence")})
            value = grouped.setdefault(key, {k: v for k, v in ref.items() if k != "source_refs"} |
                {"source_refs": [], "source_ref_observations": 0, "source_refs_truncated": False})
            observed = ref.get("source_refs", [])
            value["source_ref_observations"] += len(observed)
            for source in observed:
                if source not in value["source_refs"]:
                    if len(value["source_refs"]) < EVIDENCE_LIMIT:
                        value["source_refs"].append(source)
                    else:
                        value["source_refs_truncated"] = True
    return [grouped[key] for key in sorted(grouped)]


def links(context, scope, tid, refs):
    frozen = {"snapshot_id": context["snapshot_id"], "thread_id": tid, "include_descendants": "false"}
    value = {name: route+"?"+urlencode(frozen) for name, route in
        (("steps", "/api/steps"), ("tools", "/api/tool-calls"), ("errors", "/api/errors"),
         ("stats", "/api/stats"), ("unknowns", "/api/unknowns"), ("instructions", "/api/instructions"))}
    value["self"] = "/api/threads/"+quote(tid, safe="")+"?"+urlencode(frozen)
    value["search_template"] = "/api/search?"+urlencode(frozen)+"&q={utf8_percent_encoded_query}"
    # A single-thread snapshot cannot acquire descendants after it was frozen.
    # This navigation deliberately starts a new read and says so in its name.
    value["tree_new_query"] = "/api/threads/"+quote(tid, safe="")+"/tree?"+urlencode({"source": scope.source})
    related = []
    seen = set()
    for ref in refs:
        if ref["type"] != "session":
            continue
        params = {"source": ref["source_id"], "client": ref["client"], "client_session_id": ref["value"]}
        href = "/api/threads?"+urlencode(params)
        if href not in seen:
            seen.add(href)
            related.append({"relation": "shared_native_session", "href": href, "snapshot_bound": False,
                "establishes_parentage": False})
    return value, related[:REFERENCE_LIMIT]


def summaries(service, context, scope, entries):
    grouped = defaultdict(list)
    for entry in entries:
        grouped[entry["thread"]["thread_id"]].append(entry)
    output = []
    for tid, values in grouped.items():
        values.sort(key=lambda e: (e["row"]["started_at"], e["row"]["step_id"]))
        first, last = values[0]["row"], values[-1]["row"]
        previews = [e for e in values if e["input_preview"]]
        refs = native_refs(values)
        parents = sorted({p for e in values for p in e["thread"]["parent_thread_ids"]})
        reasons = sorted({r for e in values for r in e["thread"]["reasons"]})
        relations = {r["relation_id"] for e in values for r in e["thread"]["relations"]}
        states = {e["thread"]["identity_state"] for e in values}
        state = next(s for s in ("unresolved", "session_scope", "reported") if s in states)
        annotation = service.artifacts.get_thread_annotation(tid, as_of_revision=context["annotation_revision"])
        read_links, related = links(context, scope, tid, refs)
        output.append({"thread_id": tid, "source_id": first["source_id"], "client": first["client"],
            "identity_state": state, "native_refs": refs[:REFERENCE_LIMIT], "native_refs_total": len(refs),
            "native_refs_truncated": len(refs) > REFERENCE_LIMIT,
            "parent_thread_ids": parents[:REFERENCE_LIMIT], "parent_thread_count": len(parents),
            "parent_thread_ids_truncated": len(parents) > REFERENCE_LIMIT, "identity_reasons": reasons,
            "first_seen_at": first["started_at"], "last_seen_at": last["started_at"], "first_step_id": first["step_id"],
            "step_count": len(values), "tool_count": sum(e["tool_count"] for e in values),
            "error_count": sum(e["row"]["status"] in {"upstream_error", "network_error"} for e in values),
            "input_preview": previews[0]["input_preview"] if previews else None,
            "preview_step_id": previews[0]["row"]["step_id"] if previews else None,
            "last_input_preview": previews[-1]["input_preview"] if previews else None,
            "title": annotation["title"], "tags": annotation["tags"], "annotation_revision": annotation["revision"],
            "annotation_updated_at": annotation["updated_at"], "links": read_links, "related": related,
            "coverage": {"unresolved_steps": sum(e["thread"]["identity_state"] == "unresolved" for e in values),
                         "relation_count": len(relations)}})
    return sorted(output, key=lambda item: (item["last_seen_at"], item["thread_id"]), reverse=True)


def tree_rows(items, entries, root):
    selected = {item["thread_id"] for item in items}
    output = [{"kind": "thread", "thread": item} for item in sorted(items,
        key=lambda item: (item["thread_id"] != root, item["first_seen_at"], item["thread_id"]))]
    relations, gaps = {}, set()
    for entry in entries:
        thread = entry["thread"]
        for relation in thread["relations"]:
            relations[relation["relation_id"]] = relation
        for reason in thread["reasons"]:
            gaps.add((thread["thread_id"], reason))
    for rid in sorted(relations):
        relation = relations[rid]
        output.append({"kind": "relation", "relation": relation,
            "from_included": relation.get("from_thread_id") in selected,
            "to_included": relation.get("to_thread_id") in selected})
    output.extend({"kind": "gap", "thread_id": tid, "reason": reason} for tid, reason in sorted(gaps))
    return output
