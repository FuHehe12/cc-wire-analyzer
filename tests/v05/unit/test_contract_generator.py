"""A0-10: actual CLI-derived output detects missing or manually edited artifacts."""
import json
from pathlib import Path
import subprocess
import sys


def test_contract_generation_reproducible_and_drift_rejected(tmp_path, isolated_env):
    root = Path(__file__).resolve().parents[3]
    command = [sys.executable, str(root / "tools/build/build_contracts.py"), "--output", str(tmp_path)]
    def run(*extra):
        return subprocess.run([*command, *extra], cwd=root, capture_output=True, text=True,
                              encoding="utf-8", timeout=20, env=isolated_env.env)
    assert run("--check").returncode == 1
    generated = run()
    assert generated.returncode == 0, generated.stderr
    schema = json.loads((tmp_path / "api.schema.json").read_text(encoding="utf-8"))
    operations = {operation["operation_id"]: operation for operation in schema["x-ccwa-operations"]}
    assert {"guide.read", "runtime.get", "recording.start", "recording.stop"} <= operations.keys()
    assert all(row["input"] is not None for row in operations.values() if row["method"] == "POST")
    assert run("--check").returncode == 0
    (tmp_path / "api.types.js").write_text("// edited\n", encoding="utf-8")
    assert run("--check").returncode == 1
