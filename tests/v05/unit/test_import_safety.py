"""A0-03 import-only verification plus bad examples proving the guard fires."""
import json

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("order", ["forward", "reverse"])
def test_new_package_import_has_no_runtime_side_effects(import_probe, order):
    result = import_probe(order=order)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["modules"] and not report["violations"]


@pytest.mark.parametrize("code", [
    "import os\nos.environ.get('CCWA_V05_HOME')",
    "from pathlib import Path\nPath('business.json').read_text()",
    "from pathlib import Path\nPath('created').mkdir()",
    "import threading\nthreading.Thread(target=lambda: None).start()",
    "import socket\nsocket.socket().bind(('127.0.0.1', 5150))",
    "import subprocess\nsubprocess.Popen(['not-a-real-command'])",
    "from pathlib import Path\ntry:\n Path('created').mkdir()\nexcept Exception:\n pass",
])
def test_import_guard_rejects_real_and_swallowed_side_effects(isolated_env, import_probe, code):
    source = isolated_env.root / "guard-source"
    package = source / "ccwa"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(code, encoding="utf-8")
    result = import_probe(source=source)
    assert result.returncode != 0
    assert "import side effect" in result.stderr or "AssertionError" in result.stderr
    assert not (isolated_env.root / "created").exists()
