"""A dispatch journal is evidence of an attempt, not of a client's exit."""
import asyncio
import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from jsonschema.exceptions import ValidationError

from ccwa.app.clients import Clients
from ccwa.app.launch_artifacts import LaunchArtifacts
from ccwa.core.errors import AppError
from ccwa.core.schema import validate_json
from ccwa.query.client_contracts import register_clients
from ccwa.query.registry import Registry


@pytest.fixture
def interrupted(tmp_path, monkeypatch):
    monkeypatch.setattr("ccwa.app.launch_artifacts.write_json",
                        lambda path, data, sid: path.write_text(json.dumps(data)))
    root = tmp_path / "launches"
    manager = LaunchArtifacts(root, None)
    plan = SimpleNamespace(plan_id=str(uuid4()), launch_id=str(uuid4()), inspected=SimpleNamespace(client="dsh"),
                           files={"settings.json": b"private test settings", "overlay.json": b"{}"})
    folder = root / plan.plan_id
    folder.mkdir(parents=True)
    manager.event(plan, "prepared")
    for name, content in plan.files.items():
        (folder / name).write_bytes(content)
    manager.event(plan, "dispatching")
    journal = root / (plan.plan_id + ".json")
    live = json.loads(journal.read_text())
    stopped = live | {"owner": {"pid": os.getpid(), "created": "1"}}
    journal.write_text(json.dumps(stopped))
    return manager, folder, journal, live, stopped


def test_recovery_never_forgets_or_removes_unknown_outcome_without_confirmation(interrupted):
    manager, folder, journal, live, stopped = interrupted
    assert manager.reap() == 1
    item, = manager.interrupted()
    assert item["plan_id"] == folder.name and item["client"] == "dsh" and item["blocked"] is None
    assert item["state"] == "outcome_unknown"
    assert not {"files", "owner", "pid", "path"}.intersection(item)
    assert "private test settings" not in json.dumps(item)
    journal.write_text(json.dumps(live))
    assert not manager.interrupted()
    with pytest.raises(AppError):
        manager.confirm_cleanup(folder.name, item["revision"])
    journal.write_text(json.dumps(stopped | {"phase": "started"}))
    with pytest.raises(AppError):
        manager.confirm_cleanup(folder.name, item["revision"])
    assert folder.is_dir() and journal.exists()
    latest, = manager.interrupted()
    assert manager.confirm_cleanup(folder.name, latest["revision"]) == {"status": "cleaned"}
    assert not folder.exists() and not journal.exists()
    with pytest.raises(AppError):
        manager.confirm_cleanup(folder.name, latest["revision"])


@pytest.mark.parametrize("change", ["extra", "edited", "replaced", "bad-owner", "unknown-name", "external"])
def test_changed_targets_and_other_files_are_preserved(interrupted, change):
    manager, folder, journal, _, stopped = interrupted
    item, = manager.interrupted()
    other = folder.parent / "sentinel"
    other.write_bytes(b"{}")
    if change == "extra":
        (folder / "unexpected").write_bytes(b"keep")
    if change == "edited":
        (folder / "overlay.json").write_bytes(b"changed")
    if change == "replaced":
        (folder / "overlay.json").unlink()
        os.link(other, folder / "overlay.json")
    if change == "bad-owner":
        journal.write_text(json.dumps(stopped | {"owner": {"pid": 0, "created": None}}))
    if change == "unknown-name":
        journal.write_text(json.dumps(stopped | {"files": {"../sentinel": "0"*64}}))
    target = "../sentinel" if change == "external" else folder.name
    with pytest.raises(AppError):
        manager.confirm_cleanup(target, item["revision"])
    assert (folder / "settings.json").read_bytes() == b"private test settings"
    assert journal.exists() and (folder / "overlay.json").exists() and other.read_bytes() == b"{}"


def test_confirm_is_ui_only_checks_routes_and_does_not_touch_other_sessions(interrupted):
    manager, folder, journal, _, stopped = interrupted
    route = SimpleNamespace(origin_kind="launch", state="active", launch_id=stopped["launch_id"])
    runtime = SimpleNamespace(port=6001, changed=lambda: None)
    capture = SimpleNamespace(config=SimpleNamespace(home=folder.parent.parent, test_root=folder.parent.parent),
        runtime=runtime, guard=None, sid=None, check_line=None, routes=SimpleNamespace(lines={"first": route}),
        releasing_lines={})
    clients = Clients(capture, environ={}, user_home=folder.parent.parent)
    clients.artifacts = manager
    registry = Registry()
    register_clients(registry, clients.execute)

    def call(operation, body=None):
        spec = registry.get(operation)
        assert spec.audience == "ui" and spec.capability == "ui"
        if body:
            validate_json(dict(spec.input_schema), body)
        result = asyncio.run(clients.execute(operation, {"_context": {"owner": "window"}, "_body": body or {}}))
        validate_json(dict(spec.output_schema), result)
        return result

    blocked, = call("ui.clients.interrupted")["items"]
    assert blocked["blocked"] == "active_line"
    body = {"plan_id": folder.name, "expected_revision": blocked["revision"], "confirmed_exited": True}
    with pytest.raises(AppError):
        call("ui.clients.cleanup", body)
    assert route.state == "active" and journal.exists()
    capture.releasing_lines["first"] = capture.routes.lines.pop("first")
    assert call("ui.clients.interrupted")["items"][0]["blocked"] == "active_line"
    capture.routes.lines["first"] = capture.releasing_lines.pop("first")
    route.launch_id = str(uuid4())
    review, = call("ui.clients.interrupted")["items"]
    assert review["blocked"] is None
    body["expected_revision"] = review["revision"]
    with pytest.raises(ValidationError):
        call("ui.clients.cleanup", body | {"confirmed_exited": False})
    with pytest.raises(AppError):
        asyncio.run(clients.execute("ui.clients.cleanup", {"_body": body | {"confirmed_exited": False}}))
    assert folder.exists()
    assert call("ui.clients.cleanup", body) == {"status": "cleaned"}
    assert route.state == "active" and not journal.exists()
    assert not call("ui.clients.interrupted")["items"]
    assert not LaunchArtifacts(folder.parent, None).interrupted()


def test_live_service_only_accepts_originating_interrupted_session(interrupted):
    manager, folder, journal, live, _ = interrupted
    journal.write_text(json.dumps(live))
    runtime = SimpleNamespace(port=6001, changed=lambda: None)
    capture = SimpleNamespace(config=SimpleNamespace(home=folder.parent.parent, test_root=folder.parent.parent),
        runtime=runtime, guard=None, sid=None, check_line=None, routes=SimpleNamespace(lines={}), releasing_lines={})
    clients = Clients(capture, environ={}, user_home=folder.parent.parent)
    clients.artifacts = manager
    plan = SimpleNamespace(plan_id=folder.name, state="outcome_unknown", handle=None, launch_owner="first")
    clients.planner.plans[plan.plan_id] = plan

    def call(owner, body=None):
        return asyncio.run(clients.execute("ui.clients.cleanup" if body else "ui.clients.interrupted",
                                           {"_body": body, "_context": {"owner": owner}}))

    assert not call("second")["items"]
    review, = call("first")["items"]
    body = {"plan_id": folder.name, "expected_revision": review["revision"], "confirmed_exited": True}
    with pytest.raises(AppError):
        call("second", body)
    plan.state = "running_unobserved"
    with pytest.raises(AppError):
        call("first", body)
    plan.state, plan.handle = "outcome_unknown", object()
    with pytest.raises(AppError):
        call("first", body)
    assert folder.is_dir() and journal.is_file()
    plan.handle = None
    assert call("first", body) == {"status": "cleaned"}
    assert plan.state == "outcome_unknown"


def test_legacy_journal_does_not_guess_which_launch_is_active(interrupted):
    manager, folder, journal, _, stopped = interrupted
    del stopped["client"], stopped["launch_id"]
    journal.write_text(json.dumps(stopped))
    item, = manager.interrupted({str(uuid4())})
    assert item["client"] is None and item["blocked"] == "active_line"
    with pytest.raises(AppError):
        manager.confirm_cleanup(folder.name, item["revision"])
    latest, = manager.interrupted()
    assert manager.confirm_cleanup(folder.name, latest["revision"]) == {"status": "cleaned"}


def test_only_reviewed_unchanged_files_are_removed_even_after_restart(interrupted):
    manager, folder, journal, _, _ = interrupted
    review, = manager.interrupted()
    other = folder.parent / "unrelated"
    other.mkdir()
    (folder / "overlay.json").unlink()
    with pytest.raises(AppError):
        manager.confirm_cleanup(folder.name, review["revision"])
    assert journal.is_file() and (folder / "settings.json").is_file()
    restarted = LaunchArtifacts(folder.parent, None)
    latest, = restarted.interrupted()
    restarted.confirm_cleanup(folder.name, latest["revision"])
    assert not folder.exists() and not journal.exists() and other.is_dir()
