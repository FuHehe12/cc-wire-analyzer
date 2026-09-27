"""Real serve subprocess owner, identity handshake and bounded cleanup (APP-03)."""
from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

from .environment import IsolatedEnvironment, free_port

ROOT = Path(__file__).resolve().parents[3]


class ServeProcess:
    def __init__(self, isolated: IsolatedEnvironment, *, test_mode=True, port=None,
                 env_override=None, extra_args=()):
        self.isolated = isolated
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        self._stdout = queue.Queue()
        self.ready = None
        command = [sys.executable, "-B", str(ROOT / "src/main.py"), "serve"]
        if test_mode:
            command += ["--test-mode", "--test-root", str(isolated.root)]
        command += ["--port", str(free_port() if port is None else port), *extra_args]
        env = isolated.env | (env_override or {})
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        startupinfo = None
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = subprocess.SW_HIDE
        self.process = subprocess.Popen(
            command, cwd=ROOT, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", creationflags=flags, startupinfo=startupinfo,
        )
        self._threads = []
        for pipe, lines, output in (
            (self.process.stdout, self.stdout_lines, self._stdout),
            (self.process.stderr, self.stderr_lines, None),
        ):
            thread = threading.Thread(target=self._read, args=(pipe, lines, output), daemon=True)
            thread.start()
            self._threads.append(thread)

    @staticmethod
    def _read(pipe, lines, output):
        for line in pipe:
            lines.append(line.rstrip("\n"))
            if output is not None:
                output.put(line)

    def wait_ready(self, timeout=12.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = self._stdout.get(timeout=0.1)
            except queue.Empty:
                if self.process.poll() is not None:
                    raise AssertionError(f"serve exited {self.process.returncode}: {self.stderr_lines}")
                continue
            try:
                ready = json.loads(line)
            except ValueError as exc:
                raise AssertionError(f"Non-JSON startup output: {line!r}") from exc
            assert ready["event"] == "ready", ready
            assert {"instance_id", "boot_id", "port", "version", "pid"} <= ready.keys()
            self.ready = ready
            state = self.request("GET", "/api/runtime").json()["data"]
            assert state["instance_id"] == ready["instance_id"]
            assert state["boot_id"] == ready["boot_id"]
            assert state["pid"] == ready["pid"]
            if os.name == "nt":
                from .windows_processes import descendant_of
                assert descendant_of(ready["pid"], self.process.pid), "Ready PID is not our own child"
            else:
                assert ready["pid"] == self.process.pid
            assert state["port"] == ready["port"]
            assert state["state"] == "serving"
            return self
        raise AssertionError(f"serve did not become ready: {self.stderr_lines}")

    @property
    def url(self):
        assert self.ready is not None, "Identity handshake is required before requests"
        return f"http://127.0.0.1:{self.ready['port']}"

    def request(self, method, path, **kwargs):
        with httpx.Client(trust_env=False, timeout=4.0) as client:
            return client.request(method, self.url + path, **kwargs)

    def credentials(self):
        control = json.loads((self.isolated.home / "control.json").read_text(encoding="utf-8"))
        return {
            "instance_id": self.ready["instance_id"], "boot_id": self.ready["boot_id"],
            "credential": control["credential"],
        }

    def exchange(self, *, test_endpoint=True):
        path = "/internal/test/ui-session" if test_endpoint else "/internal/ui-session"
        response = self.request("POST", path, json=self.credentials())
        assert response.status_code == 200, response.text
        session = response.json()
        assert set(session) == {"control_session_id", "ui_token", "expires_at"}
        return session

    def finish(self, *, graceful=False, timeout=8.0):
        if self.process.poll() is None:
            if graceful:
                self.process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
            else:
                if os.name == "nt":
                    # venv python.exe can be a redirector. Kill only this live
                    # Popen's tree, never processes selected by name or port.
                    subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                                   capture_output=True, timeout=5,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
                else:
                    self.process.kill()
            self.process.wait(timeout=timeout)
        for thread in self._threads:
            thread.join(timeout=1)
        return self.process.returncode

    def cleanup(self):
        try:
            self.finish()
        finally:
            for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
                if pipe:
                    pipe.close()


def run_cli(isolated, *args, old=False, timeout=12.0):
    entry = ROOT / "src" / ("desktop.py" if old else "main.py")
    return subprocess.run([sys.executable, "-B", str(entry), *args], cwd=ROOT,
                          env=isolated.env, capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout)
