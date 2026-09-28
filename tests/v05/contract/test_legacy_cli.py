"""Offline conversion is available without starting or altering a service."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_conversion_cli_is_offline_and_keeps_input(isolated_env):
    source = isolated_env.root/"legacy.jsonl"
    source.write_text(json.dumps({"id": "synthetic-old", "ts_start": "2026-09-25T12:00:00",
        "request": {"body": {"messages": [{"role": "user", "content": "synthetic offline 中文"}]}},
        "response": {"status": 200, "content_blocks": [{"type": "text", "text": "synthetic reply"}]}})+"\n", encoding="utf-8")
    original = source.read_bytes()
    output = isolated_env.root/"converted.ccwa"
    command = [sys.executable, str(ROOT/"src/main.py"), "convert-legacy", "--input", str(source),
        "--output", str(output), "--timezone", "Asia/Shanghai"]
    result = subprocess.run(command, cwd=isolated_env.root, env=isolated_env.env, capture_output=True,
        text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["records"] == 1 and report["logical_fields_verified"] and report["input_files_unchanged"]
    assert report["fidelity"] == "reconstructed"
    assert not (isolated_env.home/"runtime.json").exists()
    assert source.read_bytes() == original and output.stat().st_size > 0
    again = subprocess.run(command, cwd=isolated_env.root, env=isolated_env.env, capture_output=True,
        text=True, encoding="utf-8", timeout=30)
    assert again.returncode != 0 and source.read_bytes() == original
    isolated_env.assert_untouched()
