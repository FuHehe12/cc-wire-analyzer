"""Owned serve readiness/lease tests; no client, UI, model or real configuration."""
import io
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from ccwa.app import opencode_server as server
from ccwa.core.errors import AppError
from ccwa.launch.plans import ProcessHandle


READY = b'{"url":"http://127.0.0.1:12345"}\n'


class Input(io.BytesIO):
    def __init__(self, process):
        super().__init__()
        self.process = process

    def close(self):
        self.process.eof = True
        if not self.process.stubborn and self.process.returncode is None:
            self.process.returncode = 0
        super().close()


class Process:
    def __init__(self, *, output=READY, error=b"", code=None, stubborn=False):
        self.returncode, self.stubborn, self.eof = code, stubborn, False
        self.stdout, self.stderr = io.BytesIO(output), io.BytesIO(error)
        self.stdin = Input(self)
        self.pid = 123
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("owned", timeout)
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = 1


class Job:
    def __init__(self):
        self.process, self.closed, self.forced = None, False, False

    def assign(self, process):
        self.process = process

    def empty(self):
        return self.process.poll() is not None

    def terminate(self):
        self.forced = True
        self.process.kill()

    def close(self):
        self.closed = True


@pytest.fixture
def harness(monkeypatch):
    state = SimpleNamespace(processes=[], calls=[], jobs=[], terminals=[], client_code=None)
    def owner():
        job = Job()
        state.jobs.append(job)
        return job
    def popen(argv, **kwargs):
        state.calls.append((argv, kwargs))
        return state.processes[len(state.calls)-1]
    def terminal(argv, **kwargs):
        state.terminals.append((argv, kwargs))
        return ProcessHandle(456, "created-exactly", SimpleNamespace(poll=lambda: state.client_code), True)
    state.terminal = terminal
    monkeypatch.setattr(server, "_owner", owner)
    monkeypatch.setattr(server.subprocess, "Popen", popen)
    monkeypatch.setattr(server.subprocess, "CREATE_NO_WINDOW", getattr(server.subprocess, "CREATE_NO_WINDOW", 0), raising=False)
    monkeypatch.setattr(server, "START_TIMEOUT", .03)
    monkeypatch.setattr(server, "STOP_TIMEOUT", .03)
    return state


def launch(harness, *, terminal=None):
    return server.start(("registered.exe",), ("registered.exe", "--standalone", "--continue", "--session", "existing"),
        cwd="owned-work", env={"OPENCODE_PASSWORD":"old", "OPENCODE_DB":"existing.db"},
        spawn_terminal=terminal or harness.terminal)


def done(handle):
    assert handle.opaque.done.wait(1), "owned cleanup did not finish"
    return handle.opaque.poll()


def test_retry_only_pre_ready_lock_then_launch_once_and_preserve_native_identity(harness):
    harness.processes = [Process(output=b"", error=b"SQLiteError: database is locked", code=1),
                         Process(output=b"", error=b"SQLiteError: database is locked", code=1), Process()]
    handle = launch(harness)
    assert len(harness.calls) == 3 and len(harness.terminals) == 1
    assert handle.pid == 456 and handle.process_started_at == "created-exactly" and handle.reliable_identity
    argv, kwargs = harness.terminals[0]
    assert argv == ["registered.exe", "--continue", "--session", "existing", "--server", "http://127.0.0.1:12345"]
    assert kwargs["env"]["OPENCODE_PASSWORD"] != "old"
    assert kwargs["env"]["OPENCODE_DB"] == "existing.db"
    assert all(call[1]["env"] == kwargs["env"] for call in harness.calls)
    assert harness.calls[0][0] == ["registered.exe", "serve", "--stdio", "--hostname", "127.0.0.1", "--port", "0"]
    assert harness.calls[0][1]["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert handle.opaque.poll() is None
    harness.client_code = 0
    assert done(handle) == 0
    assert harness.processes[-1].eof and all(job.closed for job in harness.jobs)
    assert handle.opaque.terminal_exit_code == handle.opaque.server_exit_code == 0
    assert not handle.opaque.forced_cleanup


@pytest.mark.parametrize("error,code", [(b"not a lock", 1), (b"database is locked", 1),
                                      (b"SQLiteError: database is locked", 2)])
def test_nonqualifying_startup_failure_never_retries(harness, error, code):
    harness.processes = [Process(output=b"", error=error, code=code)]
    with pytest.raises(OSError, match="opencode_server_exited_before_ready"):
        launch(harness)
    assert len(harness.calls) == 1 and not harness.terminals and harness.jobs[0].closed


def test_three_lock_failures_are_bounded_and_do_not_expose_stderr(harness):
    harness.processes = [Process(output=b"", error=b"SQLiteError: database is locked SECRET", code=1) for _ in range(3)]
    with pytest.raises(OSError) as error:
        launch(harness)
    assert "SECRET" not in str(error.value)
    assert len(harness.calls) == 3 and not harness.terminals


@pytest.mark.parametrize("url", ["https://127.0.0.1:12345", "http://localhost:12345", "http://example.com:12345",
    "http://user:pw@127.0.0.1:12345", "http://127.0.0.1:12345/?secret=x", "http://127.0.0.1:12345/#x",
    "http://127.0.0.1:12345/path", "http://127.0.0.1:0", "http://127.0.0.1:65536"])
def test_invalid_or_nonloopback_ready_never_dispatches(harness, url):
    harness.processes = [Process(output=(' {"url":"'+url+'"}\n').encode())]
    with pytest.raises(OSError, match="opencode_server_readiness_invalid"):
        launch(harness)
    assert not harness.terminals and len(harness.calls) == 1
    assert harness.processes[0].eof


def test_valid_ready_then_exit_cannot_retry_even_if_stderr_mentions_lock(harness):
    harness.processes = [Process(error=b"SQLiteError: database is locked", code=1)]
    with pytest.raises(OSError, match="opencode_server_exited_after_ready"):
        launch(harness)
    assert len(harness.calls) == 1 and not harness.terminals


def test_native_spawn_oserror_closes_owned_server_without_replaying(harness):
    harness.processes = [Process()]
    calls = []
    def fail(*args, **kwargs):
        calls.append(args)
        raise OSError("private detail")
    with pytest.raises(OSError, match="OpenCode terminal could not be started"):
        launch(harness, terminal=fail)
    assert len(calls) == 1 and harness.processes[0].eof and harness.jobs[0].closed


def test_uncertain_terminal_spawn_is_not_claimed_as_no_child(harness):
    harness.processes = [Process()]
    def fail(*args, **kwargs):
        raise RuntimeError("child may have started")
    with pytest.raises(AppError):
        launch(harness, terminal=fail)
    assert harness.processes[0].eof


@pytest.mark.parametrize("client_code", [0, 7])
def test_forced_server_cleanup_is_never_aggregate_success(harness, client_code):
    harness.processes = [Process(stubborn=True)]
    handle = launch(harness)
    harness.client_code = client_code
    assert done(handle) == (client_code or 1)
    assert handle.opaque.terminal_exit_code == client_code
    assert handle.opaque.server_exit_code == 1 and handle.opaque.forced_cleanup


def test_server_nonzero_exit_is_not_hidden_by_successful_terminal(harness):
    harness.processes = [Process()]
    handle = launch(harness)
    harness.processes[0].returncode = 9
    harness.client_code = 0
    assert done(handle) == 1
    assert handle.opaque.server_exit_code == 9 and not handle.opaque.forced_cleanup


def test_monitor_failure_or_unclean_tree_never_reports_exited(harness, monkeypatch):
    harness.processes = [Process()]
    handle = launch(harness)
    monkeypatch.setattr(handle.opaque.server, "stop", lambda: False)
    harness.client_code = 0
    deadline = time.monotonic() + 1
    while not handle.opaque.cleanup_failed and time.monotonic() < deadline:
        time.sleep(.005)
    assert handle.opaque.cleanup_failed and handle.opaque.poll() is None
    assert handle.opaque.thread.is_alive()
    monkeypatch.undo()
    assert done(handle) == 0
    assert handle.opaque.server.stopped


def test_watcher_start_failure_precedes_any_native_resource(harness, monkeypatch):
    harness.processes = [Process()]
    original = threading.Thread.start
    def fail_watcher(thread):
        if getattr(thread._target, "__name__", "") == "_watch":
            raise RuntimeError("cannot start new thread")
        return original(thread)
    monkeypatch.setattr(threading.Thread, "start", fail_watcher)
    try:
        with pytest.raises(OSError, match="monitor could not be started"):
            launch(harness)
        assert not harness.calls and not harness.terminals and not harness.jobs
    finally:
        # The pre-fix code leaks here; a failing regression still owns its fixture.
        harness.processes[0].stdin.close()
        for job in harness.jobs:
            job.close()


@pytest.mark.parametrize("stubborn", [False, True])
def test_delayed_drainer_recovers_without_losing_identity_or_blocking_poll(harness, monkeypatch, stubborn):
    release, incomplete = threading.Event(), threading.Event()
    class DelayedOutput(io.BytesIO):
        def read(self, size=-1):
            assert release.wait(3), "test did not release output drainer"
            return b""
    process = Process(stubborn=stubborn)
    process.stdout = DelayedOutput(READY)
    harness.processes = [process]
    handle = launch(harness)
    original_stop = handle.opaque.server.stop
    def observed_stop():
        result = original_stop()
        if not result:
            incomplete.set()
        return result
    monkeypatch.setattr(handle.opaque.server, "stop", observed_stop)
    try:
        harness.client_code = 0
        assert incomplete.wait(2)
        assert process.poll() == int(stubborn) and harness.jobs[0].empty()
        assert not harness.jobs[0].closed
        began = time.monotonic()
        assert handle.opaque.poll() is None
        assert time.monotonic() - began < .2
        release.set()
        assert done(handle) == int(stubborn)
        assert handle.pid == 456 and handle.process_started_at == "created-exactly" and handle.reliable_identity
        assert len(harness.terminals) == len(harness.calls) == 1
        assert harness.jobs[0].closed
        assert handle.opaque.cleanup_failed is stubborn
        assert handle.opaque.forced_cleanup is stubborn
    finally:
        release.set()
        assert original_stop()


@pytest.mark.parametrize("failure", ["ready", "terminal"])
def test_failed_dispatch_releases_the_prestarted_monitor(harness, monkeypatch, failure):
    monitors = []
    original = server._OwnedClient
    def monitor():
        result = original()
        monitors.append(result)
        return result
    monkeypatch.setattr(server, "_OwnedClient", monitor)
    harness.processes = [Process(output=b"invalid" if failure == "ready" else READY)]
    def terminal(*args, **kwargs):
        raise OSError("native spawn failed")
    with pytest.raises(OSError):
        launch(harness, terminal=terminal)
    assert len(monitors) == 1
    monitors[0].thread.join(timeout=1)
    assert not monitors[0].thread.is_alive()
    assert harness.processes[0].eof and harness.jobs[0].closed


def test_transient_terminal_poll_error_does_not_stop_a_live_server(harness):
    failed = threading.Event()
    harness.processes = [Process()]
    def poll():
        if not failed.is_set():
            failed.set()
            raise OSError("temporary native poll failure")
        return harness.client_code
    def terminal(*args, **kwargs):
        return ProcessHandle(456, "created-exactly", SimpleNamespace(poll=poll), True)
    handle = launch(harness, terminal=terminal)
    assert failed.wait(1)
    assert handle.opaque.poll() is None
    assert not harness.processes[0].eof and harness.processes[0].poll() is None
    harness.client_code = 0
    assert done(handle) == 0
    assert harness.jobs[0].closed


def test_startup_timeout_cleans_only_owned_server(harness, monkeypatch):
    harness.processes = [Process()]
    def stdout(instance):
        while instance.process.poll() is None:
            time.sleep(.005)
    monkeypatch.setattr(server._Server, "_stdout", stdout)
    with pytest.raises(OSError, match="opencode_server_start_timeout"):
        launch(harness)
    assert len(harness.calls) == 1 and not harness.terminals and harness.processes[0].eof


def test_run_subcommand_server_flag_is_not_only_a_root_flag(harness):
    harness.processes = [Process()]
    handle = server.start(("registered.exe",), ("registered.exe", "run", "--standalone", "--", "task"),
        cwd="owned-work", env={}, spawn_terminal=harness.terminal)
    assert harness.terminals[0][0] == ["registered.exe", "run", "--server", "http://127.0.0.1:12345", "--", "task"]
    harness.client_code = 0
    assert done(handle) == 0


def test_job_assignment_failure_kills_original_process_but_retains_uncertainty(harness, monkeypatch):
    harness.processes = [Process()]
    def fail(_job, _process):
        raise OSError("assignment failed")
    monkeypatch.setattr(Job, "assign", fail)
    with pytest.raises(AppError):
        launch(harness)
    assert harness.processes[0].killed and harness.jobs[0].closed and not harness.terminals


def test_readiness_monitor_exception_closes_lease_and_does_not_dispatch(harness, monkeypatch):
    harness.processes = [Process()]
    def fail(_server):
        raise RuntimeError("private data")
    monkeypatch.setattr(server._Server, "endpoint", fail)
    with pytest.raises(OSError, match="OpenCode readiness monitor failed"):
        launch(harness)
    assert harness.processes[0].eof and harness.jobs[0].closed and not harness.terminals


def test_bounded_stderr_and_oversized_readiness_are_not_exposed(harness):
    harness.processes = [Process(output=b"x" * (server.READY_LIMIT + 10), error=b"z" * (server.OUTPUT_LIMIT * 3))]
    with pytest.raises(OSError, match="opencode_server_readiness_invalid"):
        launch(harness)
    assert len(harness.calls) == 1 and not harness.terminals


def late_exit_candidate(exit_code, *, error=b"SQLiteError: database is locked"):
    """Both drainers reached EOF; OS exit becomes observable only through wait."""
    waits = []
    process = SimpleNamespace(returncode=None)
    process.poll = lambda: process.returncode
    def wait(timeout=None):
        waits.append(timeout)
        if exit_code is None:
            raise subprocess.TimeoutExpired("owned", timeout)
        process.returncode = exit_code
        return exit_code
    process.wait = wait
    candidate = object.__new__(server._Server)
    candidate.process, candidate.threads = process, []
    candidate.stderr, candidate.stderr_lock = bytearray(error), threading.Lock()
    return candidate, waits


def test_confirm_real_exit_after_pipe_eof_before_allowing_lock_retry():
    candidate, waits = late_exit_candidate(1)
    assert candidate.process.poll() is None
    assert candidate.retryable_lock() is True
    assert candidate.process.poll() == 1
    assert len(waits) == 1 and 0 < waits[0] <= 1


@pytest.mark.parametrize("exit_code", [None, 0, 2])
def test_late_unknown_or_other_exit_is_never_treated_as_lock_exit_one(exit_code):
    candidate, _ = late_exit_candidate(exit_code)
    assert candidate.retryable_lock() is False


def test_unrelated_stderr_does_not_wait_for_or_reinterpret_process_exit():
    candidate, waits = late_exit_candidate(1, error=b"unrelated startup error")
    assert candidate.retryable_lock() is False
    assert waits == [] and candidate.process.poll() is None
