"""Newly added suites cannot silently disappear from the default checks."""
import importlib.util
import sys
from pathlib import Path

import pytest


@pytest.fixture
def gate(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location("verify_all_under_test", root / "tools/checks/verify_all.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    for suite in ("unit", "contract"):
        directory = tmp_path / "tests/v05" / suite
        directory.mkdir(parents=True)
        (directory / "test_fixture.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    return module


def test_registered_recursive_pytest_suites_are_accepted(gate):
    nested = gate.ROOT / "tests/v05/unit/nested/test_added.py"
    nested.parent.mkdir()
    nested.write_text("", encoding="utf-8")
    assert gate.unregistered_v05_tests() == []


def test_shards_are_complete_and_independent_of_file_size(gate):
    nested = gate.ROOT / "tests/v05/unit/more"
    nested.mkdir()
    for i in range(9):
        (nested / f"new_{i}_test.py").write_bytes(b"#" * (i + 1))
    files, flags = gate._split_pytest_targets(["tests/v05/unit", "tests/v05/contract", "-m", "not manual"])
    assert flags == ["-m", "not manual"] and len(files) == 11
    assert gate._select_shard_files(files, None) == gate._select_shard_files(files, (1, 1)) == files

    def split(items, n):
        buckets = [gate._select_shard_files(items, (k, n)) for k in range(1, n + 1)]
        assert sorted(f for bucket in buckets for f in bucket) == sorted(files)
        assert all(buckets)
        return buckets

    original = [split(files, n) for n in (2, 3, 4)]
    for i, file in enumerate(files):
        (gate.ROOT / file).write_bytes(b"#" * (100 - i))
    assert [split(files[::-1], n) for n in (2, 3, 4)] == original


def test_shards_assign_slow_files_first_and_keep_contract_cost(gate, monkeypatch):
    weights = {"contract/test_a.py": 12, "contract/test_b.py": 8,
               "unit/test_a.py": 2, "unit/test_b.py": 3, "unit/test_c.py": 9}
    monkeypatch.setattr(gate, "_SHARD_WEIGHTS", weights)
    files = ["tests/v05/" + key for key in weights]
    for f in files:
        (gate.ROOT / f).touch()
    parts = [gate._select_shard_files(files, (k, 2)) for k in (1, 2)]
    assert parts == [[files[0], files[3], files[2]], [files[1], files[4]]]


def test_empty_shard_never_falls_back_to_collecting_everything(gate, tmp_path, monkeypatch):
    command = [gate.PY, "-m", "pytest", "tests/v05/unit"]
    monkeypatch.setattr(gate.subprocess, "call", lambda *a, **kw: pytest.fail("empty shard ran pytest"))
    with pytest.raises(ValueError, match="分片"):
        gate._run_pytest_sharded(command, {}, tmp_path, 1, (2, 2))


def test_unknown_python_suite_and_unregistered_js_fail(gate):
    for relative in ("mystery/test_added.py", "mystery/added_test.py", "e2e/test_added.py", "unregistered/services.test.mjs"):
        target = gate.ROOT / "tests/v05" / relative
        target.parent.mkdir(exist_ok=True)
        target.write_text("", encoding="utf-8")
    errors = gate.unregistered_v05_tests()
    assert len(errors) == 4
    assert any("services.test.mjs" in error for error in errors)


def test_missing_framework_registration_and_empty_suite_fail(gate, monkeypatch):
    monkeypatch.setattr(gate, "STEPS", [])
    assert len(gate.unregistered_v05_tests()) == 2
    (gate.ROOT / "tests/v05/unit/test_fixture.py").unlink()
    assert any("为空" in error for error in gate.unregistered_v05_tests())


def test_nested_legacy_selftest_still_needs_explicit_registration(gate):
    target = gate.ROOT / "tests/legacy/nested_selftest.py"
    target.parent.mkdir()
    target.write_text("", encoding="utf-8")
    assert gate.unregistered_selftests() == ["tests/legacy/nested_selftest.py"]


@pytest.mark.parametrize("cases, expected, summary", [
    ("", 1, "没有实际执行"),
    ("<testcase><skipped/></testcase>", 1, "没有实际执行"),
    ("<testcase/><testcase><skipped/></testcase>", 0, "部分通过"),
    ("<testcase/>", 0, "全部 1 条通过"),
    ("<testcase><failure/></testcase>", 1, "测试报告含失败项"),
])
def test_gate_checks_report_even_when_framework_exits_zero(gate, monkeypatch, capsys, cases, expected, summary):
    command = [gate.PY, "-m", "pytest", "tests/v05/unit", "tests/v05/contract"]
    monkeypatch.setattr(gate, "STEPS", [("pytest", command, "")])
    monkeypatch.setattr(sys, "argv", ["verify_all"])

    def run(args, **kwargs):
        report = Path(next(arg.split("=", 1)[1] for arg in args if arg.startswith("--junitxml=")))
        report.write_text(f"<testsuites>{cases}</testsuites>", encoding="utf-8")
        return 0

    monkeypatch.setattr(gate.subprocess, "call", run)
    assert gate.main() == expected
    output = capsys.readouterr().out
    assert summary in output
    if "全部" not in summary:
        assert "全部 1 条通过" not in output


def test_empty_node_file_is_not_a_real_test(gate):
    report = gate.ROOT / "node.xml"
    report.write_text(
        f'<testsuites><testcase name="empty.test.mjs" classname="test" file="{gate.ROOT / "empty.test.mjs"}"/>'
        '</testsuites>', encoding="utf-8")
    with pytest.raises(ValueError, match="没有用例"):
        gate.report_counts(report)
