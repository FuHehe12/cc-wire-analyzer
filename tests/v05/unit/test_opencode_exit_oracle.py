"""A completed task and owned termination are required; exit 1 alone never passes."""
import importlib.util
import json
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[3] / "tools/probes/opencode_exit_oracle.py"
SPEC = importlib.util.spec_from_file_location("opencode_exit_oracle", PATH)
ORACLE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ORACLE)


@pytest.fixture
def evidence():
    # Independent synthetic timestamps: response 170, completed 180, kill starts
    # 200, private service ends 210, taskkill ends 220, CLI ends 240.
    result = {"client_version": "2.1.4", "platform": "win32", "clients": [], "children": [], "sessions": [], "exchanges": [],
              "postconditions": {name: True for name in ORACLE.POSTCONDITIONS}}
    for index in (1, 2):
        cli, server, killer = index * 10, index * 10 + 1, index * 10 + 2
        sid, line = f"session-{index}", f"line-{index}"
        result["clients"].append({"pid": cli, "exit_code": 0, "forced": False, "exited_filetime": 240, "session_id": sid, "line_id": line,
            "stdout": json.dumps({"type": "text", "part": {"text": "synthetic response"}}), "stderr": "level=INFO complete", "expected_text": "synthetic response"})
        result["children"].extend([
            {"pid": server, "parent_pid": cli, "image": "opencode.exe", "exit_code": 1, "forced": False,
             "created_filetime": 100, "exited_filetime": 210, "command_line": "opencode.exe serve --stdio --port 0", "ports": [6000 + index]},
            {"pid": killer, "parent_pid": cli, "image": "taskkill.exe", "exit_code": 0, "forced": False,
             "created_filetime": 200, "exited_filetime": 220, "command_line": f"taskkill /pid {server} /T /F", "ports": []},
        ])
        result["sessions"].append({"id": sid, "outcome": "succeeded", "assistant_finish": "stop", "completed_filetime": 180})
        result["exchanges"].append({"session_id": sid, "line_id": line, "finished_filetime": 170,
            "request_state": "complete", "response_state": "complete", "request_sha256": "a" * 64, "upstream_request_sha256": "a" * 64,
            "response_sha256": "b" * 64, "upstream_response_sha256": "b" * 64})
    return result


def test_completed_owned_termination_passes_without_step_finish_event(evidence):
    assert ORACLE.evaluate(evidence)["status"] == "pass"


def test_duplicate_cleanup_128_only_after_own_target_has_ended(evidence):
    evidence["children"].append({"pid": 13, "parent_pid": 10, "image": "taskkill.exe", "exit_code": 128,
        "forced": False, "created_filetime": 225, "exited_filetime": 230, "command_line": "taskkill /pid 11 /T /F", "ports": []})
    assert ORACLE.evaluate(evidence)["status"] == "pass"
    evidence["children"][-1]["created_filetime"] = 205
    assert "unexplained_cleanup_exit:13" in ORACLE.evaluate(evidence)["failures"]


@pytest.mark.parametrize("mutation,expected", [
    (lambda e: e["children"][0].update(exited_filetime=190), "private_exit_not_owned_termination:11"),
    (lambda e: e["children"][1].update(exit_code=128), "unexplained_cleanup_exit:12"),
    (lambda e: e["children"][1].update(command_line="taskkill /pid 21 /T /F"), "invalid_cleanup_target:12"),
    (lambda e: e["children"][1].update(command_line="taskkill /pid 999 /T /F"), "invalid_cleanup_target:12"),
    (lambda e: e["children"][0].update(exit_code=7), "unexpected_private_exit:11"),
    (lambda e: e["children"][0].update(exit_code=259, exited_filetime=0), "process_not_ended:11"),
    (lambda e: e["children"][0].update(forced=True), "diagnostic_forced_process:11"),
    (lambda e: e["children"][0].update(ports=[]), "private_start_evidence_missing:11"),
    (lambda e: e["clients"][0].update(exit_code=1), "cli_failed:10"),
    (lambda e: e["clients"][0].update(stderr="SQLiteError: database is locked"), "unhandled_client_error:10"),
    (lambda e: e["clients"][0].update(stdout='{"type":"error"}'), "unhandled_client_error:10"),
    (lambda e: e["sessions"][0].update(outcome="running"), "task_not_completed:10"),
    (lambda e: e["sessions"][0].update(completed_filetime=205), "termination_before_task_complete:11"),
    (lambda e: e["exchanges"][0].update(finished_filetime=205), "termination_before_task_complete:11"),
    (lambda e: e["exchanges"][0].update(response_state="partial"), "capture_incomplete"),
    (lambda e: e["exchanges"][0].update(response_sha256="c" * 64), "response_bytes_differ"),
    (lambda e: e["exchanges"][0].update(line_id="other"), "wrong_capture_line"),
    (lambda e: e.update(client_version="2.1.5"), "unverified_exit_semantics"),
    (lambda e: e.update(platform="darwin"), "unverified_exit_semantics"),
])
def test_real_failures_are_not_explained_away(evidence, mutation, expected):
    mutation(evidence)
    verdict = ORACLE.evaluate(evidence)
    assert verdict["status"] == "fail"
    assert expected in verdict["failures"]


@pytest.mark.parametrize("condition", ORACLE.POSTCONDITIONS)
def test_every_independent_cleanup_check_is_required(evidence, condition):
    evidence["postconditions"][condition] = False
    assert f"postcondition_failed:{condition}" in ORACLE.evaluate(evidence)["failures"]


@pytest.mark.parametrize("value", [None, {}, {"client_version": "2.1.4", "platform": "win32", "clients": []}])
def test_incomplete_evidence_fails_closed(value):
    assert ORACLE.evaluate(value)["status"] == "fail"


def test_early_wal_crash_then_cleanup_128_is_failure(evidence):
    # Matches the actual cold-start shape: server dies before its owner cleans
    # it, cleanup returns 128, no successful session was completed.
    evidence["children"][0].update(exited_filetime=120)
    evidence["children"][1].update(exit_code=128)
    evidence["clients"][0].update(exit_code=1, stdout="", stderr="SQLiteError: database is locked")
    evidence["sessions"][0].update(outcome="failed")
    verdict = ORACLE.evaluate(evidence)
    assert verdict["status"] == "fail"
    assert "cli_failed:10" in verdict["failures"]
    assert "task_not_completed:10" in verdict["failures"]


def test_command_line_entry_returns_failure_for_bad_file(tmp_path, capsys):
    path = tmp_path / "evidence.json"
    path.write_text("{}")
    assert ORACLE.main([str(path)]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "fail"
