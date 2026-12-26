"""Exercise a built 0.5 executable in synthetic paths; never downloads or installs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tests/v05"))
from support.environment import IsolatedEnvironment, free_port
from support.upstream import FakeUpstream
import httpx


def check_isolated_entry(executable, fixture, options):
    # A normal build answers help. Refuse it before trying a no-argument launch.
    stripped = {key: value for key, value in fixture.env.items() if not key.startswith("CCWA_V05_")}
    incomplete = fixture.env.copy()
    del incomplete["CCWA_V05_DSH_CONFIG"]
    before = set(fixture.root.rglob("*"))
    checks = []
    with tempfile.TemporaryDirectory(prefix="ccwa-outside-") as outside:
        invalid = fixture.env | {"CCWA_V05_HOME": str(Path(outside).resolve() / "data")}
        for name, args, env in (
            ("missing_environment", ["help", "--json"], stripped),
            ("direct_launch", [], stripped),
            ("missing_client_path", ["help", "--json"], incomplete),
            ("outside_root", ["help", "--json"], invalid),
        ):
            result = subprocess.run([str(executable), *args], timeout=30, **(options | {"env": env}))
            if result.returncode != 2 or result.stdout:
                raise AssertionError(f"Expected isolated package rejection: {name}")
            if set(fixture.root.rglob("*")) != before or any(Path(outside).iterdir()):
                raise AssertionError(f"Rejected launch created runtime files: {name}")
            fixture.assert_untouched()
            checks.append(name)
    return checks


def run(executable, *, isolated_test=False):
    with tempfile.TemporaryDirectory(prefix="ccwa-package-smoke-") as directory:
        fixture = IsolatedEnvironment.create(Path(directory))
        options = {"env": fixture.env, "cwd": directory, "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE, "stdin": subprocess.DEVNULL, "encoding": "utf-8"}
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        help_result = subprocess.run([str(executable), "help", "--json"], **options, timeout=30)
        assert help_result.returncode == 0 and "steps.list" in help_result.stdout, help_result.stderr
        json.loads(help_result.stdout)
        guard_checks = check_isolated_entry(executable, fixture, options) if isolated_test else []
        invalid = subprocess.run([str(executable), "unsupported-command"], **options, timeout=30)
        assert invalid.returncode != 0 and "invalid choice" in invalid.stderr
        assert not (fixture.home/"runtime.json").exists()
        process = subprocess.Popen([str(executable), "serve", "--test-mode", "--test-root", str(fixture.root),
            "--port", str(free_port())], **options)
        lines = queue.Queue()
        reader = threading.Thread(target=lambda: [lines.put(line) for line in process.stdout], daemon=True)
        reader.start()
        try:
            try:
                ready = json.loads(lines.get(timeout=30))
            except queue.Empty:
                raise AssertionError("Packaged service did not report readiness") from None
            assert ready["event"] == "ready"
            origin = f"http://127.0.0.1:{ready['port']}"
            with httpx.Client(trust_env=False, timeout=10) as client, FakeUpstream() as fake:
                state = client.get(origin+"/api/runtime").json()["data"]
                assert state["boot_id"] == ready["boot_id"] and state["state"] == "serving"
                for path in ("/v05/", "/static/v05/app.mjs", "/static/v05/services/contracts.mjs",
                    "/static/fonts/Inter.ttf", "/api/ai-guide?format=json", "/view", "/api/steps?format=html"):
                    response = client.get(origin+path)
                    assert response.status_code == 200 and response.content, (path, response.status_code)
                credentials = json.loads((fixture.home/"control.json").read_text(encoding="utf-8"))
                token = client.post(origin+"/internal/ui-session", json=credentials).json()["ui_token"]
                def call(path, body):
                    response = client.post(origin+path, json=body, headers={"X-CCWA-UI-Token": token, "Idempotency-Key": str(uuid4())})
                    assert response.status_code in (200, 202), response.text
                    return response.json()["data"]
                line = call("/api/ui/lines", {"upstream_url": fake.url, "origin_kind": "manual"})
                state = client.get(origin+"/api/runtime").json()["data"]
                call("/api/recording/start", {"mode": "manual", "line_ids": [line["line_id"]], "expected_runtime_revision": state["runtime_revision"]})
                response = client.post(line["proxy_url"]+"/v1/messages", json={"model": "synthetic", "messages": [{"role":"user", "content":"packaged smoke"}]})
                assert response.status_code == 200, response.text
                deadline = time.monotonic()+15
                while time.monotonic() < deadline:
                    steps = client.get(origin+"/api/steps").json()["data"]["items"]
                    if steps and steps[0].get("protocol") in {"messages", "anthropic"}:
                        break
                    time.sleep(.1)
                assert steps and steps[0]["fidelity"] == "exact"
                cli = subprocess.run([str(executable), "query", "runtime.get"], **options, timeout=30)
                assert cli.returncode == 0 and json.loads(cli.stdout)["data"]["boot_id"] == ready["boot_id"], cli.stderr
                state = client.get(origin+"/api/runtime").json()["data"]
                call("/api/recording/stop", {"expected_runtime_revision": state["runtime_revision"]})
                assert client.post(line["proxy_url"]+"/v1/messages", json={"messages": []}).status_code == 200
            fixture.assert_untouched()
            return {"executable": str(executable), "sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
                **({"isolated_rejections": guard_checks} if isolated_test else {}),
                "version": ready["version"], "checks": ["redirected_help", "invalid_command", "serve", "resources",
                    "read_only_html", "record_and_forward", "query_cli", "stop_keeps_forwarding", "client_files_unchanged"],
                "native_window": "not_exercised", "real_update": "not_exercised", "platform": sys.platform}
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=10,
                        creationflags=subprocess.CREATE_NO_WINDOW)
                else:
                    process.terminate()
                process.wait(timeout=10)
            process.stdout.close()
            process.stderr.close()
            fixture.assert_untouched()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--isolated-test", action="store_true", help="同时验证专用测试包拒绝无隔离环境启动")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    result = run(args.executable.resolve(), isolated_test=args.isolated_test)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text+"\n", encoding="utf-8")
    print(text)
