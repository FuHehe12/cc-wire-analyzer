# feature_ids: CON-01, CON-05, NFR-02, NFR-05
"""Owned OpenCode 2.1.4 stdio server, followed by one native terminal.

Only a confirmed pre-ready SQLite lock may retry. No task-bearing terminal is
replayed. The inherited data/config paths are preserved; stdin is the server's
ownership lease, including when the CCWA process dies.
"""
import json
import secrets
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from ccwa.core.errors import AppError
from ccwa.launch.plans import ProcessHandle

START_TIMEOUT = 15.0
STOP_TIMEOUT = 5.0
MAX_ATTEMPTS = 3
OUTPUT_LIMIT = 65536
READY_LIMIT = 4096


class _Job:
    """Retained Windows ownership, assigned before waiting for readiness.

    Assignment is immediately after Popen, not an assertion that no native
    bootstrap child could have existed before assignment. No TUI/task is
    dispatched until assignment and readiness both succeed.
    """
    def __init__(self):
        import ctypes
        from ctypes import wintypes as w
        self.ctypes, self.w = ctypes, w
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]
        class Counters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]
        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Counters)] + [
                (name, ctypes.c_size_t) for name in ("ProcessMemoryLimit", "JobMemoryLimit", "PeakProcessMemoryUsed", "PeakJobMemoryUsed")]
        class Accounting(ctypes.Structure):
            _fields_ = [(name, ctypes.c_longlong) for name in
                ("TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodTotalKernelTime")] + [
                (name, w.DWORD) for name in ("TotalPageFaultCount", "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses")]
        self.Accounting = Accounting
        for name, args, result in (
            ("CreateJobObjectW", [ctypes.c_void_p, w.LPCWSTR], w.HANDLE),
            ("SetInformationJobObject", [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL),
            ("QueryInformationJobObject", [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p], w.BOOL),
            ("AssignProcessToJobObject", [w.HANDLE, w.HANDLE], w.BOOL),
            ("TerminateJobObject", [w.HANDLE, w.UINT], w.BOOL),
            ("CloseHandle", [w.HANDLE], w.BOOL),
        ):
            function = getattr(self.kernel, name)
            function.argtypes, function.restype = args, result
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError("OpenCode process ownership unavailable")
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            self.close()
            raise OSError("OpenCode process ownership unavailable")

    def assign(self, process):
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise OSError("OpenCode process ownership unavailable")

    def empty(self):
        info = self.Accounting()
        if not self.kernel.QueryInformationJobObject(self.handle, 1, self.ctypes.byref(info), self.ctypes.sizeof(info), None):
            return False
        return info.ActiveProcesses == 0

    def terminate(self):
        if not self.kernel.TerminateJobObject(self.handle, 1):
            raise OSError("OpenCode process cleanup incomplete")

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _owner():
    if sys.platform != "win32":
        raise OSError("OpenCode owned server is unavailable on this platform")
    return _Job()


def _ready_url(raw):
    try:
        value = json.loads(raw.decode("utf-8", "strict"))
        if not isinstance(value, dict) or set(value) != {"url"} or not isinstance(value["url"], str):
            raise ValueError()
        url = value["url"]
        parts = urlsplit(url)
        port = parts.port
        if (parts.scheme != "http" or not port or not 1 <= port <= 65535
                or parts.netloc != f"127.0.0.1:{port}" or parts.path not in ("", "/")
                or parts.query or parts.fragment or "?" in url or "#" in url
                or any(ord(char) <= 32 for char in url)):
            raise ValueError()
        return url
    except (ValueError, UnicodeError, TypeError):
        raise ValueError("OpenCode readiness invalid") from None


class _Server:
    def __init__(self, command, cwd, env):
        self.process = None
        self.owner = _owner()
        self.ready = threading.Event()
        self.first_line = None
        self.stderr = bytearray()
        self.stderr_lock = threading.Lock()
        self.forced = False
        self.stopped = False
        self.stop_lock = threading.Lock()
        self.threads = []
        try:
            self.process = subprocess.Popen([*command, "serve", "--stdio", "--hostname", "127.0.0.1", "--port", "0"],
                cwd=cwd, env=env, shell=False, close_fds=True, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError:
            self.owner.close()
            raise OSError("OpenCode server could not be started") from None
        except BaseException:
            self.owner.close()
            raise AppError("outcome_unknown", details={"reason": "opencode_server_start_uncertain"}) from None
        try:
            self.owner.assign(self.process)
        except BaseException:
            # Assignment failed: retain uncertainty about bootstrap descendants.
            try:
                self.process.kill()
                self.process.wait(timeout=STOP_TIMEOUT)
            except BaseException:
                pass
            self.owner.close()
            self._close_streams()
            raise AppError("outcome_unknown", details={"reason": "opencode_process_ownership_unavailable"}) from None
        try:
            for function in (self._stdout, self._stderr):
                thread = threading.Thread(target=function, daemon=True)
                thread.start()
                self.threads.append(thread)
        except BaseException:
            if _stop(self):
                raise OSError("OpenCode output monitor could not be started") from None
            raise AppError("outcome_unknown", details={"reason": "opencode_server_cleanup_incomplete"}) from None

    def _stdout(self):
        try:
            line = self.process.stdout.readline(READY_LIMIT + 1)
            self.first_line = line if len(line) <= READY_LIMIT else b"invalid"
            self.ready.set()
            while self.process.stdout.read(4096):
                pass  # Always drain; only one bounded readiness line is retained.
        except (OSError, ValueError):
            self.ready.set()

    def _stderr(self):
        try:
            while chunk := self.process.stderr.read(4096):
                with self.stderr_lock:
                    self.stderr.extend(chunk)
                    del self.stderr[:-OUTPUT_LIMIT]
        except (OSError, ValueError):
            pass

    def endpoint(self):
        deadline = time.monotonic() + START_TIMEOUT
        while not self.ready.wait(min(.05, max(0, deadline - time.monotonic()))):
            if self.process.poll() is not None:
                self.ready.wait(.2)
                break
            if time.monotonic() >= deadline:
                return None, "opencode_server_start_timeout"
        if self.first_line:
            try:
                url = _ready_url(self.first_line)
            except ValueError:
                return None, "opencode_server_readiness_invalid"
            if self.process.poll() is not None:
                return None, "opencode_server_exited_after_ready"
            return url, None
        return None, "opencode_server_exited_before_ready"

    def retryable_lock(self):
        for thread in self.threads:
            thread.join(timeout=.3)
        with self.stderr_lock:
            message = bytes(self.stderr)
        if b"SQLiteError" not in message or b"database is locked" not in message:
            return False
        code = self.process.poll()
        if code is None:
            # Pipe EOF can precede the OS exit notification. Confirm the actual
            # exit before closing stdin or killing anything; never infer code 1.
            try:
                code = self.process.wait(timeout=1.0)
            except (subprocess.TimeoutExpired, OSError):
                return False
        return code == 1

    def _close_streams(self):
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def stop(self):
        """Return whether the entire retained job exited; never report force as normal."""
        with self.stop_lock:
            if self.stopped:
                return True
            try:
                self.process.stdin.close()
            except (OSError, ValueError):
                pass
            deadline = time.monotonic() + STOP_TIMEOUT
            while self.process.poll() is None or not self.owner.empty():
                if time.monotonic() >= deadline:
                    self.forced = True
                    try:
                        self.owner.terminate()
                    except OSError:
                        return False
                    break
                time.sleep(.02)
            try:
                self.process.wait(timeout=STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                return False
            deadline = time.monotonic() + STOP_TIMEOUT
            while not self.owner.empty():
                if time.monotonic() >= deadline:
                    return False
                time.sleep(.02)
            for thread in self.threads:
                thread.join(timeout=.2)
            if any(thread.is_alive() for thread in self.threads):
                return False  # Do not block on a BufferedReader held by a live drainer.
            self.stopped = True
            self.owner.close()
            self._close_streams()
            return True


class _OwnedClient:
    def __init__(self):
        self.terminal = self.server = None
        self.terminal_exit_code = None
        self.server_exit_code = None
        self.forced_cleanup = False
        self.cleanup_failed = False
        self.done = threading.Event()
        self.attached = threading.Event()
        self.thread = threading.Thread(target=self._watch, daemon=True)
        self.thread.start()

    def _watch(self):
        self.attached.wait()
        if self.terminal is None:
            return  # Startup failed before handing a terminal to this monitor.
        while True:
            try:
                code = self.terminal.opaque.poll()
                if code is None:
                    time.sleep(.05)
                    continue
                self.terminal_exit_code = code
                if _stop(self.server):
                    self.server_exit_code = self.server.process.returncode
                    self.forced_cleanup = self.server.forced
                    self.cleanup_failed = self.forced_cleanup or self.server_exit_code != 0
                    self.done.set()
                    return
            except Exception:
                # Keep the retained identities when a native poll fails transiently.
                # An uncertain terminal must not cause its server to be stopped.
                pass
            self.cleanup_failed = True
            # A drainer or Job exit notification may lag process exit. Keep owning
            # and checking it off the request thread; poll() must never block here.
            time.sleep(.1)

    def poll(self):
        if not self.done.is_set():
            return None
        return self.terminal_exit_code or (1 if self.cleanup_failed else 0)


def _stop(server):
    """Exceptional cleanup still closes the lease and addresses only our job."""
    try:
        return server.stop()
    except BaseException:
        server.forced = True
        try:
            server.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            server.owner.terminate()
            server.process.wait(timeout=STOP_TIMEOUT)
            if not server.owner.empty():
                return False
            for thread in server.threads:
                thread.join(timeout=.2)
            if any(thread.is_alive() for thread in server.threads):
                return False
            server.owner.close()
            server._close_streams()
            server.stopped = True
            return True
        except BaseException:
            return False


def start(command, argv, *, cwd, env, spawn_terminal):
    """Start one owned server, then dispatch the native terminal exactly once."""
    command, argv = tuple(command), tuple(argv)
    if not command or argv[:len(command)] != command:
        raise OSError("OpenCode launch arguments invalid")
    extra = argv[len(command):]
    if extra.count("--standalone") != 1 or "--server" in extra:
        raise OSError("OpenCode launch arguments invalid")
    environment = dict(env) | {"OPENCODE_PASSWORD": secrets.token_urlsafe(32)}
    # Establish the monitor before creating any native resource: thread startup
    # failure cannot strand a server or lose an already dispatched terminal.
    try:
        owned = _OwnedClient()
    except Exception:
        raise OSError("OpenCode monitor could not be started") from None
    try:
        server = None
        for attempt in range(MAX_ATTEMPTS):
            server = _Server(command, cwd, environment)
            try:
                url, reason = server.endpoint()
            except BaseException:
                if _stop(server):
                    raise OSError("OpenCode readiness monitor failed") from None
                raise AppError("outcome_unknown", details={"reason": "opencode_server_cleanup_incomplete"}) from None
            if url is not None:
                break
            retry = reason == "opencode_server_exited_before_ready" and server.retryable_lock()
            if not _stop(server):
                raise AppError("outcome_unknown", details={"reason": "opencode_server_cleanup_incomplete"})
            if not retry or attempt == MAX_ATTEMPTS - 1:
                raise OSError(reason) from None  # No native terminal was dispatched, job proven empty.
            time.sleep(.1 * (attempt + 1))
        if server.process.poll() is not None:
            if not _stop(server):
                raise AppError("outcome_unknown", details={"reason": "opencode_server_cleanup_incomplete"})
            raise OSError("opencode_server_exited_after_ready")
        arguments = [item for item in extra if item != "--standalone"]
        # Subcommands such as run have their own server flag. Put it after the
        # subcommand, but before any literal argument separator.
        position = arguments.index("--") if "--" in arguments else len(arguments)
        actual = [*command, *arguments[:position], "--server", url, *arguments[position:]]
        try:
            terminal = spawn_terminal(actual, cwd=cwd, env=environment, shell=False)
        except BaseException as error:
            cleaned = _stop(server)
            if cleaned and isinstance(error, OSError):
                raise OSError("OpenCode terminal could not be started") from None
            raise AppError("outcome_unknown", details={"reason": "opencode_terminal_start_uncertain"}) from None
        if not isinstance(terminal, ProcessHandle) or not terminal.reliable_identity:
            _stop(server)
            raise AppError("outcome_unknown", details={"reason": "opencode_terminal_identity_unavailable"})
        owned.terminal, owned.server = terminal, server
        return ProcessHandle(terminal.pid, terminal.process_started_at, owned,
                             reliable_identity=terminal.reliable_identity)
    finally:
        owned.attached.set()  # Success hands off ownership; failure releases the idle monitor.
