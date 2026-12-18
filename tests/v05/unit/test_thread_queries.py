"""Independent thread lookup and frozen navigation using synthetic wire records."""
import json
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.core.schema import json_value, validate_json
from ccwa.query.registry import Registry
from ccwa.query.thread_contracts import register_threads
from ccwa.query.thread_service import ThreadService
from test_timeline_store import system, record, publish


def query(system, operation="threads.list", params=None, thread=None):
    service = ThreadService(system[3].reads)
    registry = Registry()
    register_threads(registry, lambda *args: None)
    arguments = registry.validate_params(operation, params or {})
    result = service.read(operation, arguments | {"_context": {"path": {"id": thread} if thread else {}}})
    validate_json(json_value(registry.get(operation).output_schema), result)
    return result


def follow(system, operation, link, thread=None):
    params = {key: values[0] for key, values in parse_qs(urlsplit(link).query).items()}
    return query(system, operation, params, thread)


def family(system):
    main = record(system, session="shared")
    for actor in ("worker-a", "worker-b"):
        record(system, session="shared", actor=actor, request={"model": "synthetic", "max_tokens": 20,
            "system": "x-anthropic-billing-header: cc_version=2.1.280; cc_is_subagent=true;",
            "messages": [{"role": "user", "content": "do the child task"}]})
    publish(system)
    return main


def wire(system, *, client="opencode", session="parent", parent=None, launch=None, text="task", extra_headers=()):
    headers = [("content-type", "application/json")]
    if client == "opencode":
        headers += [("user-agent", "opencode/2.0.15"), ("x-opencode-session", session)]
        if parent:
            headers.append(("x-parent-session-id", parent))
    else:
        headers += [("user-agent", "claude-cli/2.1.280"), ("x-claude-code-session-id", session)]
    headers.extend(extra_headers)
    raw = system[0]
    handle = raw.begin({"line_id": "fixture-line", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "headers": headers,
        "started_utc_us": 1780185599999999, "launch_id": launch})
    raw.offer(handle, "request", json.dumps({"model": "synthetic", "max_tokens": 20,
        "messages": [{"role": "user", "content": text}]}).encode())
    raw.event(handle, "response_headers", {"status_code": 200}, headers=(("content-type", "application/json"),))
    raw.offer(handle, "response", json.dumps({"id": "r", "type": "message", "role": "assistant",
        "model": "synthetic", "content": [{"type": "text", "text": "done"}], "stop_reason": "end_turn"}).encode())
    raw.finish(handle, status_code=200)
    assert raw.flush()
    return handle


def test_shared_session_is_three_threads_and_native_actor_resolves_one(system):
    family(system)
    data = query(system, params={"client_session_id": "shared"})["data"]
    assert data["total_items"] == 3
    assert len({item["thread_id"] for item in data["items"]}) == 3
    ambiguous = query(system, "threads.resolve", {"client": "claude_code", "client_session_id": "shared"})["data"]
    assert ambiguous["status"] == "ambiguous" and ambiguous["candidate_count"] == 3
    result = query(system, "threads.resolve", {"client": "claude_code", "client_session_id": "shared",
        "native_actor_id": "worker-a"})["data"]
    assert result["status"] == "unique" and result["candidate_count"] == 1
    assert any(ref["type"] == "actor" and ref["value"] == "worker-a" for ref in result["candidates"][0]["native_refs"])
    assert result["candidates"][0]["identity_state"] == "reported"


def test_native_lookup_requires_client_and_does_not_choose_a_first_match(system):
    record(system, session="same")
    wire(system, session="same")
    publish(system)
    with pytest.raises(AppError) as caught:
        query(system, "threads.resolve", {"client_session_id": "same"})
    assert caught.value.code == "bad_parameter"
    for client in ("claude_code", "opencode"):
        result = query(system, "threads.resolve", {"client": client, "client_session_id": "same"})["data"]
        assert result["status"] == "unique"
        assert result["candidates"][0]["client"] == client
    missing = query(system, "threads.resolve", {"client": "opencode", "client_session_id": "absent"})["data"]
    assert missing["status"] == "not_found" and missing["candidate_count"] == 0


def test_missing_identity_still_has_thread_and_step_lookup(system):
    handle = record(system, session="")
    publish(system)
    result = query(system, "threads.resolve", {"step_id": handle.step_id})["data"]
    assert result["status"] == "unique"
    item, = result["candidates"]
    assert item["identity_state"] == "unresolved" and item["coverage"]["unresolved_steps"] == 1
    assert item["first_step_id"] == handle.step_id
    detail = query(system, "threads.get", thread=item["thread_id"])["data"]
    assert detail["thread"]["thread_id"] == item["thread_id"]


def test_conflicting_native_session_can_be_found_and_read_without_claiming_known_identity(system):
    handle = wire(system, client="claude", session="first",
        extra_headers=(("x-claude-code-session-id", "second"),))
    publish(system)
    result = query(system, "threads.resolve", {"client": "claude_code", "client_session_id": "first"})
    item, = result["data"]["candidates"]
    assert result["data"]["status"] == "unique" and item["identity_state"] == "unresolved"
    detail = follow(system, "threads.get", item["links"]["self"], item["thread_id"])
    assert detail["data"]["thread"]["first_step_id"] == handle.step_id


def test_launch_lookup_excludes_concurrent_unrelated_requests(system):
    launch = str(uuid4())
    wire(system, session="main", launch=launch)
    wire(system, session="child", parent="main", launch=launch)
    wire(system, session="noise", launch=str(uuid4()))
    wire(system, session="legacy")
    publish(system)
    listing = query(system, params={"launch_id": launch})["data"]
    assert listing["total_items"] == 2
    result = query(system, "threads.resolve", {"launch_id": launch, "limit": 1})
    assert result["data"]["status"] == "ambiguous" and result["data"]["candidate_count"] == 2
    tail = follow(system, "threads.resolve", result["next"]["page"])
    assert len(tail["data"]["candidates"]) == 1 and not tail["next"]["page"]


def test_shared_session_navigation_does_not_assert_parentage(system):
    main = family(system)
    resolved = query(system, "threads.resolve", {"step_id": main.step_id})["data"]["candidates"][0]
    tree = query(system, "threads.tree", thread=resolved["thread_id"])
    nodes = [row["thread"] for row in tree["data"]["items"] if row["kind"] == "thread"]
    assert len(nodes) == 1
    related, = resolved["related"]
    assert related["relation"] == "shared_native_session" and not related["establishes_parentage"]
    assert follow(system, "threads.list", related["href"])["data"]["total_items"] == 3


def test_tree_pages_nodes_relations_and_missing_trigger_and_child_links(system):
    parent = wire(system)
    wire(system, session="child", parent="parent")
    wire(system, session="background")
    publish(system)
    tid = query(system, "threads.resolve", {"step_id": parent.step_id})["data"]["candidates"][0]["thread_id"]
    page = query(system, "threads.tree", {"limit": 1, "max_bytes": 8192}, tid)
    rows, snapshots = [], set()
    while True:
        assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) <= 8192
        rows.extend(page["data"]["items"])
        snapshots.add(page["snapshot_id"])
        if not page["next"]["page"]:
            break
        page = follow(system, "threads.tree", page["next"]["page"], tid)
    assert len(snapshots) == 1
    nodes = [row["thread"] for row in rows if row["kind"] == "thread"]
    assert len(nodes) == 2
    assert any(row["kind"] == "relation" and row["relation"]["resolution_state"] == "accepted" for row in rows)
    child = next(item for item in nodes if item["thread_id"] != tid)
    detail = follow(system, "threads.get", child["links"]["self"], child["thread_id"])
    assert detail["data"]["thread"]["step_count"] == 1


def test_directory_cursor_keeps_old_records_and_annotation_revision(system):
    family(system)
    first = query(system, params={"client_session_id": "shared", "limit": 1})
    item = first["data"]["items"][0]
    system[1].save_thread_annotation(item["thread_id"], source_id=item["source_id"], expected_revision=0,
        title="Renamed", tags=["review"], note="check result")
    record(system, session="shared", actor="later")
    publish(system)
    items, page = list(first["data"]["items"]), first
    while page["next"]["page"]:
        page = follow(system, "threads.list", page["next"]["page"])
        items.extend(page["data"]["items"])
    assert len(items) == 3 and all(i["title"] == "" for i in items)
    old = follow(system, "threads.get", item["links"]["self"], item["thread_id"])
    assert old["data"]["annotation"]["revision"] == 0
    new = query(system, "threads.get", thread=item["thread_id"])
    assert new["data"]["annotation"]["title"] == "Renamed"
    selected = query(system, params={"client_session_id": "shared", "tag": ["review"], "q": "renamed"})
    assert selected["data"]["total_items"] == 1


def test_input_search_is_not_limited_to_preview(system):
    record(system, request={"model": "synthetic", "max_tokens": 20,
        "messages": [{"role": "user", "content": "a"*600+"needle😀"}]})
    publish(system)
    data = query(system, params={"client_session_id": "s", "q": "needle😀"})["data"]
    assert data["total_items"] == 1 and data["items"][0]["input_preview"] == "a"*256


def test_cursor_rejects_changed_filters_and_small_budget(system):
    family(system)
    first = query(system, params={"client_session_id": "shared", "limit": 1})
    cursor = parse_qs(urlsplit(first["next"]["page"]).query)["cursor"][0]
    with pytest.raises(AppError) as caught:
        query(system, params={"cursor": cursor, "tag": ["changed"]})
    assert caught.value.code == "cursor_mismatch"
    with pytest.raises(AppError) as caught:
        query(system, params={"client_session_id": "shared", "max_bytes": 20})
    assert caught.value.code == "input_too_large"


def test_annotation_is_shared_revision_checked_write_and_rejects_unknown_thread(system):
    record(system)
    publish(system)
    item = query(system, params={"client_session_id": "s"})["data"]["items"][0]
    registry = Registry()
    register_threads(registry, lambda *args: None)
    spec = registry.get("threads.annotate")
    assert spec.audience == "shared" and spec.idempotency == "required"
    body = {"expected_revision": 0, "title": "Investigation", "tags": ["sample"], "note": "Evidence"}
    registry.validate_body("threads.annotate", body)
    reservation = system[1].idem_begin("shared", "threads.annotate", str(uuid4()), body)
    service = ThreadService(system[3].reads)
    result = service.read("threads.annotate", {"_body": body,
        "_context": {"path": {"id": item["thread_id"]}, "reservation": reservation}})
    validate_json(json_value(spec.output_schema), result)
    assert result["revision"] == 1 and result["note"] == "Evidence"
    with pytest.raises(AppError) as caught:
        service.read("threads.annotate", {"_body": body,
            "_context": {"path": {"id": "thread_missing"}, "reservation": reservation}})
    assert caught.value.code == "not_found"
    with pytest.raises(AppError):
        registry.validate_body("threads.annotate", body | {"tags": ["x"*65]})


def test_background_thread_pages_use_thread_routes_and_frozen_totals(system):
    from ccwa.query.jobs import JobManager
    from ccwa.query.reads import ReadService

    family(system)
    manager = JobManager(system[1])
    reads = ReadService(system[0], system[2], system[1], jobs=manager)
    service = reads.threads
    service.jobs.should_defer = lambda context: True
    manager.start()
    try:
        first = service.read("threads.list", {"client_session_id": "shared", "limit": 1})
        assert first["next"]["page"].startswith("/api/threads?")
        assert first["data"]["job"]["job_id"] and first["coverage"]["selected"] is None
        assert manager.wait_idle(20)
        assert manager.get(first["data"]["job"]["job_id"])["state"] == "succeeded"
        ids, page = [], first
        while page["next"]["page"]:
            cursor = parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]
            page = service.read("threads.list", {"cursor": cursor})
            ids.extend(item["thread_id"] for item in page["data"]["items"])
            assert page["data"]["total_items"] == 3
            assert page["snapshot_id"] == first["snapshot_id"]
        assert len(ids) == len(set(ids)) == 3
    finally:
        manager.close()


def test_whole_second_precedes_fraction_and_ties_use_same_step_order(system):
    from test_timeline_store import read
    stamp = 1780185600000000
    later = record(system, stamp=stamp+1, session="shared")
    first = record(system, stamp=stamp, session="shared")
    tied = record(system, stamp=stamp, session="shared")
    record(system, stamp=stamp, session="earlier")
    publish(system)
    bounds = {"since": "0001-01-01T00:00:00Z", "until": "9999-12-31T23:59:59Z", "limit": 1}
    page = query(system, params=bounds)
    item, = page["data"]["items"]
    expected = min(first.step_id, tied.step_id)
    assert item["first_step_id"] == expected and item["preview_step_id"] == expected
    assert item["first_seen_at"] < item["last_seen_at"]
    other = follow(system, "threads.list", page["next"]["page"])
    assert other["data"]["items"][0]["thread_id"] != item["thread_id"]
    assert other["snapshot_id"] == page["snapshot_id"]
    session, = read(system, params={"client_session_id": "shared"})["data"]["items"]
    assert session["preview_step_id"] == expected
    assert session["last_seen_at"] == item["last_seen_at"]
    assert later.step_id != expected


def test_step_resolution_and_thread_pages_over_background_threshold(system):
    from ccwa.query.cursors import canonical
    from ccwa.query.jobs import JobManager
    from ccwa.query.reads import ReadService

    handles = [wire(system, session="s-"+str(i), text="read source "+str(i)) for i in range(33)]
    publish(system)
    selectors = {"step_id": handles[-1].step_id}
    lookup = query(system, "threads.resolve", selectors)
    expected = lookup["data"]
    assert expected["status"] == "unique" and expected["candidates"][0]["first_step_id"] == handles[-1].step_id
    args = {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z", "limit": 3}
    direct = query(system, params=args)
    assert len(direct["data"]["items"]) == 3 and direct["next"]["page"]
    budget = len(canonical(direct)) + 12
    manager = JobManager(system[1])
    service = ReadService(system[0], system[2], system[1], jobs=manager).threads
    manager.start()
    try:
        def pages(operation, arguments):
            result = service.read(operation, arguments)
            job = result["data"]["job"]["job_id"]
            assert manager.wait_idle(20) and manager.get(job)["state"] == "succeeded"
            while result["next"]["page"]:
                cursor = parse_qs(urlsplit(result["next"]["page"]).query)["cursor"][0]
                result = service.read(operation, {"cursor": cursor})
                yield result
        resolved, = pages("threads.resolve", selectors | {"snapshot_id": lookup["snapshot_id"]})
        assert resolved["snapshot_id"] == lookup["snapshot_id"]
        assert resolved["data"] == expected
        steps = []
        for page in pages("threads.list", args | {"max_bytes": budget}):
            assert len(canonical(page)) <= budget
            assert page["data"]["total_items"] == 33
            steps.extend(item["first_step_id"] for item in page["data"]["items"])
        assert len(steps) == 33 and set(steps) == {h.step_id for h in handles}
    finally:
        manager.close()
