"""Build checks must release their temporary version samples."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import sys
import tempfile
from unittest.mock import patch

import pytest


@pytest.mark.unit
def test_build_check_only_cleans_its_own_directory(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[3] / "tools/build/build.py"
    # The standalone script loads local helpers and configures its own stdout.
    with patch.dict(sys.modules), patch.object(sys, "path", sys.path.copy()), redirect_stdout(StringIO()):
        check = runpy.run_path(str(script))["self_test"]
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    other = tmp_path / "ccwa_build_other"
    other.mkdir()
    marker = other / "_version.py"
    marker.write_bytes(b"preserve")

    for _ in range(2):
        assert check() == 0
        assert list(tmp_path.iterdir()) == [other]
    with patch.object(Path, "read_text", return_value="invalid"):
        assert check() == 1
    assert list(tmp_path.iterdir()) == [other]
    with patch.object(Path, "read_text", side_effect=OSError("after write")):
        with pytest.raises(OSError, match="after write"):
            check()
    assert list(tmp_path.iterdir()) == [other]
    assert marker.read_bytes() == b"preserve"
