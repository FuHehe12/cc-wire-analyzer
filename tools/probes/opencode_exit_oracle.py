# feature_ids: CON-01, CON-05, NFR-05
"""Offline verdict for Windows OpenCode 2.1.4 standalone completion evidence.

This never starts a client or reads its database. The probe must supply observed
process timestamps (Windows FILETIME), sanitized cleanup commands, completed
sessions, exact wire hashes, and independently measured cleanup postconditions.
Private exit 1 is accepted only during its owner's successful taskkill, after
task completion. See local issue 261104_OpenCode并发启动WAL锁与退出判据.

Upstream v2.1.4: packages/cli/src/services/standalone.ts and
packages/util/src/cross-spawn-spawner.ts (killGroup/stop/finalizer).
JSON step_finish is not mandatory: run/noninteractive.ts also finishes through
session.wait + reconcile. Persisted succeeded/finish=stop remains mandatory.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re


POSTCONDITIONS = (
    "all_owned_processes_ended", "all_ports_closed", "configuration_unchanged",
    "recording_stopped", "lines_released", "ccwa_exited_zero",
    "client_database_ok", "capture_count_matches",
)
ERROR = re.compile(r"level=(?:ERROR|FATAL)|unhandled|uncaught|Traceback|SQLiteError|SQLITE_BUSY|database is locked", re.I)
KILL = re.compile(r"taskkill(?:\.exe)? /pid ([1-9][0-9]*) /T /F", re.I)


def evaluate(evidence):
    """Return a failing verdict for incomplete, malformed, or unexplained input.

    Required sections: client_version/platform, clients, children, sessions,
    exchanges, and postconditions. Commands are normalized PID/flags only.
    All timestamps ending in _filetime are comparable 100 ns UTC ticks; session
    completion timestamps must include their measurement precision upper bound.
    """
    failures, explanations = [], []
    try:
        if evidence["client_version"] != "2.1.4" or evidence["platform"] != "win32":
            return {"status": "fail", "failures": ["unverified_exit_semantics"], "explanations": []}
        clients, children = evidence["clients"], evidence["children"]
        if not isinstance(clients, list) or not clients or not isinstance(children, list):
            raise ValueError("process lists")
        by_pid = {row["pid"]: row for row in children}
        owners = {row["pid"]: row for row in clients}
        if len(by_pid) != len(children) or len(owners) != len(clients) or set(by_pid) & set(owners):
            raise ValueError("duplicate process identity")
        for row in clients + children:
            if type(row["pid"]) is not int or row["pid"] <= 0 or type(row["exit_code"]) is not int:
                raise ValueError("process identity")
            if row["forced"] is not False:
                failures.append(f"diagnostic_forced_process:{row['pid']}")
            if type(row["exited_filetime"]) is not int or row["exited_filetime"] <= 0 or row["exit_code"] == 259:
                failures.append(f"process_not_ended:{row['pid']}")

        def owner(row):
            seen = set()
            while row["parent_pid"] in by_pid:
                if row["parent_pid"] in seen:
                    raise ValueError("cyclic process ancestry")
                seen.add(row["parent_pid"])
                row = by_pid[row["parent_pid"]]
            return row["parent_pid"]

        servers = [row for row in children if row["image"].lower() == "opencode.exe"]
        if len(servers) != len(clients) or {owner(row) for row in servers} != set(owners):
            failures.append("private_server_ownership_incomplete")
        cleanup = []
        for row in children:
            if owner(row) not in owners:
                failures.append(f"unowned_descendant:{row['pid']}")
            if type(row["created_filetime"]) is not int or not 0 < row["created_filetime"] <= row["exited_filetime"]:
                failures.append(f"invalid_process_times:{row['pid']}")
            match = KILL.fullmatch(row.get("command_line") or "")
            if not match:
                continue
            target = by_pid.get(int(match[1]))
            if row["image"].lower() not in ("cmd.exe", "taskkill.exe") or target not in servers or owner(row) != owner(target):
                failures.append(f"invalid_cleanup_target:{row['pid']}")
                continue
            cleanup.append((row, target))
            if row["exit_code"] == 128 and 0 < target["exited_filetime"] <= row["created_filetime"]:
                explanations.append(f"cleanup_target_already_ended:{row['pid']}:{target['pid']}")
            elif row["exit_code"] != 0:
                failures.append(f"unexplained_cleanup_exit:{row['pid']}")

        sessions = {row["id"]: row for row in evidence["sessions"]}
        exchanges = evidence["exchanges"]
        if len(sessions) != len(clients) or not exchanges:
            failures.append("completed_session_evidence_incomplete")
        for client in clients:
            sid = client["session_id"]
            session = sessions.get(sid)
            if client["exit_code"] != 0:
                failures.append(f"cli_failed:{client['pid']}")
            events = [json.loads(line) for line in client["stdout"].splitlines() if line.strip()]
            if not any(row.get("type") == "text" and row.get("part", {}).get("text") == client["expected_text"] for row in events):
                failures.append(f"response_missing:{client['pid']}")
            if any(row.get("type") == "error" for row in events) or ERROR.search(client["stderr"]):
                failures.append(f"unhandled_client_error:{client['pid']}")
            if not session or session["outcome"] != "succeeded" or session["assistant_finish"] != "stop":
                failures.append(f"task_not_completed:{client['pid']}")
                continue
            completed = session["completed_filetime"]
            wires = [row for row in exchanges if row["session_id"] == sid]
            if type(completed) is not int or completed <= 0 or not wires:
                failures.append(f"completion_evidence_missing:{client['pid']}")
                continue
            for wire in wires:
                if type(wire["finished_filetime"]) is not int or not 0 < wire["finished_filetime"] <= client["exited_filetime"]:
                    failures.append(f"response_not_finished:{client['pid']}")
                if wire["request_state"] != "complete" or wire["response_state"] != "complete":
                    failures.append("capture_incomplete")
                for direction in ("request", "response"):
                    digest = wire[f"{direction}_sha256"]
                    if not re.fullmatch(r"[0-9a-f]{64}", digest) or digest != wire[f"upstream_{direction}_sha256"]:
                        failures.append(f"{direction}_bytes_differ")
                if wire["line_id"] != client["line_id"]:
                    failures.append("wrong_capture_line")
            for server in (row for row in servers if owner(row) == client["pid"]):
                if server["command_line"] != "opencode.exe serve --stdio --port 0" or not server["ports"]:
                    failures.append(f"private_start_evidence_missing:{server['pid']}")
                if server["exit_code"] == 1:
                    kills = [row for row, target in cleanup if target is server and row["image"].lower() == "taskkill.exe" and row["exit_code"] == 0
                             and row["created_filetime"] <= server["exited_filetime"] <= row["exited_filetime"]]
                    if not kills:
                        failures.append(f"private_exit_not_owned_termination:{server['pid']}")
                    elif not any(completed < row["created_filetime"] and all(w["finished_filetime"] < row["created_filetime"] for w in wires) for row in kills):
                        failures.append(f"termination_before_task_complete:{server['pid']}")
                    else:
                        explanations.append(f"completed_then_owned_termination:{server['pid']}")
                elif server["exit_code"] != 0:
                    failures.append(f"unexpected_private_exit:{server['pid']}")
                elif completed > server["exited_filetime"] or any(w["finished_filetime"] > server["exited_filetime"] for w in wires):
                    failures.append(f"server_ended_before_task_complete:{server['pid']}")
        if any(row["session_id"] not in sessions for row in exchanges):
            failures.append("unmatched_exchange")
        explained = {row["pid"] for row, _ in cleanup} | {row["pid"] for row in servers}
        if any(row["exit_code"] != 0 and row["pid"] not in explained for row in children):
            failures.append("unexplained_descendant_exit")
        for name in POSTCONDITIONS:
            if evidence["postconditions"].get(name) is not True:
                failures.append(f"postcondition_failed:{name}")
    except (KeyError, TypeError, ValueError, AttributeError):
        failures.append("malformed_or_missing_evidence")
    return {"status": "fail" if failures else "pass", "failures": sorted(set(failures)), "explanations": explanations}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="Isolated, redacted lifecycle evidence JSON")
    args = parser.parse_args(argv)
    try:
        result = evaluate(json.loads(args.evidence.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        result = {"status": "fail", "failures": ["unreadable_evidence"], "explanations": []}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
