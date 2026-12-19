"""Manual, isolated measurements. All inputs use synthetic fixtures."""
import argparse
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from statistics import median
import sys
import tempfile
from time import perf_counter
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]


def emit(**fields):
    print(json.dumps(fields, sort_keys=True), flush=True)


def storage(home):
    """Read only the benchmark's disposable databases, including committed WAL pages."""
    from ccwa.store.db import opened
    for path in home.rglob("derived.sqlite"):
        with opened(path, readonly=True) as db:
            def rows(sql):
                return [tuple(row) for row in db.execute(sql)]
            page_bytes = rows("PRAGMA page_size")[0][0]
            pages = rows("PRAGMA page_count")[0][0]
            try:
                tables = rows("SELECT name,sum(pgsize) FROM dbstat GROUP BY name ORDER BY sum(pgsize) DESC")
            except sqlite3.OperationalError as error:
                if "no such table: dbstat" not in str(error):
                    raise
                tables = None
            emit(database=str(path.relative_to(home)), logical_bytes=pages*page_bytes,
                 pages=pages, page_bytes=page_bytes, free_pages=rows("PRAGMA freelist_count")[0][0],
                 bytes_by_object=tables,
                 generations=rows("SELECT state,count(*) FROM generations GROUP BY state"),
                 contents=rows("SELECT count(*),count(DISTINCT read_ref) FROM contents"),
                 chunks=rows("SELECT count(*),sum(length(data)),count(DISTINCT sha256) FROM content_chunks"),
                 entities=rows("SELECT kind,count(*) FROM entities GROUP BY kind"))


@contextmanager
def opened_fixture(factory, *args):
    generator = factory.__wrapped__(*args)
    try:
        yield next(generator)
    finally:
        next(generator, None)


def rebuild(home, patch):
    from ccwa.store.timeline_spool import TimelineSpool
    from ccwa.store.derived import DerivedStore
    from test_review_scale import test_535_records_and_300_step_conversation_measure_full_first_rebuild
    from test_timeline_store import system

    calls = Counter()
    current = "other"
    phase = TimelineSpool.phase

    def measure(self, name, action):
        nonlocal current
        current = name
        try:
            return phase(self, name, action)
        finally:
            current = "other"

    def count(cls, name):
        func = getattr(cls, name)

        def timed(self, *args, **kwargs):
            calls[current+"."+name] += 1
            return func(self, *args, **kwargs)
        patch.setattr(cls, name, timed)

    patch.setattr(TimelineSpool, "phase", measure)
    for cls, name in ((TimelineSpool, "step"), (DerivedStore, "read_content"),
                      (DerivedStore, "read_entity"), (TimelineSpool, "link")):
        count(cls, name)
    with opened_fixture(system, home) as fixture:
        test_535_records_and_300_step_conversation_measure_full_first_rebuild(fixture, home, patch)
        emit(calls=calls)
        storage(home)


def sample(action, repeats=3):
    elapsed = []
    for _ in range(repeats):
        start = perf_counter()
        result = action()
        elapsed.append((perf_counter()-start)*1000)
    return round(median(elapsed), 3), result


def compare_algorithms(patch):
    from ccwa.analysis.alignment import aligned
    from ccwa.analysis.normalization import Reader
    from ccwa.query import analysis_compare as query

    def reader(text):
        return Reader(lambda offset, n: text[offset:offset+n], len(text))

    shared = "".join(f"line {i:06d}\n" for i in range(20000))
    a, b = "old\n"+shared+"x", "new\n"+shared+"y"
    elapsed, changes = sample(lambda: list(aligned(reader(a), reader(b), limits=set())))
    assert len(changes) == 2
    emit(lines=20000, line_median_ms=elapsed)

    texts = {"a": "ab"*1500, "b": "ab"*750+"X"+"ab"*750}
    metadata = {side: [{"kind": "text", "field": "text", "role": "user", "length": 1,
                        "start_char": i, "end_char": i+1, "digest": sha256(char.encode()).hexdigest()}
                       for i, char in enumerate(text)] for side, text in texts.items()}
    inputs = {side: {"length": len(text)} for side, text in texts.items()}
    cache = SimpleNamespace(texts=lambda side, offset, length: texts[side][offset:offset+length])
    with patch.context() as local:
        local.setattr(query, "sections", lambda _, side: iter(metadata[side]))
        elapsed, changes = sample(lambda: list(query.section_changes(cache, {"inputs": inputs}, lambda: None, set())))
        assert len(changes) == 1 and changes[0]["b_text"] == "X" and changes[0]["a_start"] == 1500
        emit(sections=3000, section_median_ms=elapsed)


def compare_reads(fixture):
    from support.processes import ServeProcess
    from support.upstream import FakeUpstream
    from test_question_budgets_http import capture_pair
    from test_analysis_queries import analysis, request, completed, checked
    from test_timeline_store import system, record, publish

    text = "bcde"*32768
    pair = [request(system=text), request(system="added"+text)]
    with opened_fixture(system, fixture.root/"local") as store:
        a, b = [record(store, request=item) for item in pair]
        publish(store)
        with opened_fixture(analysis, store) as service:
            params = {"a": a.step_id, "b": b.step_id, "part": "system", "max_bytes": 32768}
            cold, result = sample(lambda: completed(service, "compare.get", params), 1)
            params["snapshot_id"] = result["snapshot_id"]
            warm, cached = sample(lambda: checked(service, "compare.get", params))
            assert result["data"] == cached["data"]
            assert result["data"]["changes"][0]["b_text"] == "added"
            emit(service_first_ms=cold, service_cached_median_ms=warm, input_chars=len(text))

    server = ServeProcess(fixture)
    try:
        server.wait_ready()
        with FakeUpstream() as upstream:
            a, b = capture_pair(server, upstream, pair)
            url = f"/api/compare?a={a['step_id']}&b={b['step_id']}&part=system&max_bytes=32768"

            def fetch(path):
                reply = server.request("GET", path, timeout=30)
                assert reply.status_code == 200
                return reply.json()

            cold, result = sample(lambda: fetch(url), 1)
            warm, cached = sample(lambda: fetch(url+"&snapshot_id="+result["snapshot_id"]))
            assert result["data"] == cached["data"]
            assert result["data"]["changes"][0]["b_text"] == "added"
            emit(http_first_ms=cold, http_cached_median_ms=warm, input_chars=len(text))
        server.finish(graceful=True)
    finally:
        server.cleanup()


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel.OpenProcess.restype = wintypes.HANDLE
    _kernel.K32GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessMemoryCounters), wintypes.DWORD)
    _kernel.K32GetProcessMemoryInfo.restype = wintypes.BOOL
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel.CloseHandle.restype = wintypes.BOOL


def working_set_peak(pid):
    """Only inspect the test server's handshake-verified process."""
    if sys.platform == "win32":
        # Sampling a long run must not wait for a shell to start.
        process = _kernel.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            counters = _ProcessMemoryCounters(cb=ctypes.sizeof(_ProcessMemoryCounters))
            if not _kernel.K32GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
                raise ctypes.WinError(ctypes.get_last_error())
            return counters.PeakWorkingSetSize
        finally:
            _kernel.CloseHandle(process)
    if sys.platform == "linux":
        for line in Path(f"/proc/{int(pid)}/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1])*1024
    return None


def transport(fixture):
    import gzip
    import tracemalloc
    import httpx
    from support.environment import IsolatedEnvironment
    from support.processes import ServeProcess
    from support.upstream import FakeUpstream
    from support.protocol_samples import complete_body, encoded
    from test_capture_http import line, start
    from test_query_http import eventually
    from ccwa.protocol.transport import replay, ReplayState
    from ccwa.protocol.types import WireChunk

    body = complete_body("messages") | {"content": [{"type": "text", "text": "abcd"*1048576}]}
    response = encoded(body)
    for encoding in ("identity", "gzip"):
        wire = gzip.compress(response, mtime=0) if encoding == "gzip" else response
        state, digest = ReplayState(), sha256()
        tracemalloc.start()
        try:
            for segment in replay([WireChunk(wire, 0, 1)], [("content-encoding", encoding)], state=state):
                digest.update(segment.data)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert not state.reasons and state.decoded_bytes == len(response)
        assert digest.digest() == sha256(response).digest()
        child = IsolatedEnvironment.create(fixture.root/encoding)
        server = ServeProcess(child)
        try:
            server.wait_ready()
            with FakeUpstream() as upstream:
                upstream.replies["large"] = body
                token = server.exchange()["ui_token"]
                route = line(server, upstream.url, token)
                assert start(server, [route["line_id"]], token).status_code == 200
                pid = server.ready["pid"]
                before = working_set_peak(pid)
                with httpx.Client(trust_env=False, timeout=60) as client:
                    with client.stream("POST", route["proxy_url"]+"/v1/messages",
                            headers={"X-Fixture-Reply": "large", "X-Fixture-Encoding": encoding, "Accept-Encoding": encoding},
                            json={"model": "synthetic", "max_tokens": 20,
                                  "messages": [{"role": "user", "content": "fixture"}]}) as reply:
                        assert reply.status_code == 200
                        actual = sha256()
                        for chunk in reply.iter_raw():
                            actual.update(chunk)
                        assert actual.digest() == sha256(wire).digest()
                delivered = working_set_peak(pid)
                eventually(server, "/api/steps?limit=1", lambda page: page["data"]["items"] and
                    page["data"]["items"][0]["parse_state"] == "complete", timeout=180)
                emit(encoding=encoding, decoded_bytes=len(response), wire_bytes=len(wire),
                     decoder_python_peak_bytes=peak, server_before_peak_bytes=before,
                     server_delivered_peak_bytes=delivered, server_parsed_peak_bytes=working_set_peak(pid))
            server.finish(graceful=True)
        finally:
            server.cleanup()
            child.assert_untouched()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["rebuild", "compare", "transport"])
    args = parser.parse_args()
    sys.path[:0] = [str(ROOT/name) for name in ("src", "tests/v05", "tests/v05/unit", "tests/v05/contract")]
    import pytest
    from support.environment import IsolatedEnvironment

    with tempfile.TemporaryDirectory(prefix="ccwa-measure-") as td, pytest.MonkeyPatch.context() as patch:
        fixture = IsolatedEnvironment.create(Path(td)/"fixture")
        allowed = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "PROGRAMFILES", "PROGRAMDATA",
                   "SYSTEMDRIVE", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "HOME", "USERPROFILE",
                   "APPDATA", "LOCALAPPDATA", "NO_PROXY", "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE",
                   "OPENCODE_CONFIG", "DSH_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"}
        fixture.env = {k: v for k, v in fixture.env.items() if k.upper() in allowed or k.startswith("CCWA_")}
        fixture.env.update(TEMP=td, TMP=td, TMPDIR=td)
        for key in list(os.environ):
            patch.delenv(key)
        for key, value in fixture.env.items():
            patch.setenv(key, value)
        patch.setattr(tempfile, "tempdir", td)
        try:
            if args.mode == "rebuild":
                rebuild(fixture.home, patch)
            elif args.mode == "transport":
                transport(fixture)
            else:
                compare_algorithms(patch)
                compare_reads(fixture)
        finally:
            fixture.assert_untouched()


if __name__ == "__main__":
    main()
