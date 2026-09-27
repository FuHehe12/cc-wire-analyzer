"""A0 test collection and isolated fixtures (APP-03/04, NFR-05/07)."""
from __future__ import annotations

import sys
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = str(ROOT / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from support.environment import IsolatedEnvironment
from support.processes import ServeProcess


def pytest_collection_modifyitems(items):
    """Directory is authoritative; conflicting category marks are collection errors."""
    categories = {"unit", "contract", "e2e"}
    base = Path(__file__).parent
    for item in items:
        try:
            relative = Path(item.path).relative_to(base)
        except ValueError:
            continue
        category = relative.parts[0]
        if category not in categories:
            raise pytest.UsageError(f"Unclassified v05 test: {item.nodeid}")
        declared = {m.name for m in item.iter_markers()} & categories
        if declared - {category}:
            raise pytest.UsageError(f"Wrong v05 category for {item.nodeid}: {declared}")
        if not declared:
            item.add_marker(getattr(pytest.mark, category))


@pytest.fixture
def isolated_env():
    with tempfile.TemporaryDirectory(prefix="ccwa-v05-") as directory:
        fixture = IsolatedEnvironment.create(Path(directory))
        try:
            yield fixture
        finally:
            fixture.assert_untouched()


@pytest.fixture
def serve_factory(isolated_env):
    processes = []

    def start(*, wait=True, isolated=None, **kwargs):
        process = ServeProcess(isolated or isolated_env, **kwargs)
        processes.append(process)
        return process.wait_ready() if wait else process

    yield start
    for process in reversed(processes):
        process.cleanup()


@pytest.fixture
def server(serve_factory):
    return serve_factory()


@pytest.fixture
def fake_upstream():
    from support.upstream import FakeUpstream
    with FakeUpstream() as upstream:
        yield upstream


@pytest.fixture
def import_probe(isolated_env):
    def run(source=Path(SRC), order="forward"):
        env = isolated_env.env | {"PYTHONPATH": str(source)}
        probe = Path(__file__).parent / "support/import_probe.py"
        return subprocess.run([sys.executable, "-B", str(probe), str(source), order],
                              cwd=isolated_env.root, env=env, capture_output=True,
                              text=True, encoding="utf-8", timeout=15)
    return run
