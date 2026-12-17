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
