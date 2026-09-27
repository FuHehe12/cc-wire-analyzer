"""A0: newly added suites cannot silently disappear from the default checks."""
import importlib.util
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
