"""Document ownership tests: current planning, archived feature sources and standalone program."""
from __future__ import annotations
import copy
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools/checks"), str(ROOT / "tools/build")]
import architecture_audit
import build_docs
import design_audit
import docs_links_audit
import docs_sources
import feature_index
import planning_audit
import rules_for
import verify_all


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def rejects(action, exception=(ValueError, OSError)):
    try:
        action()
    except exception:
        return
    raise AssertionError("Expected invalid input to fail")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="ccwa-doc-ownership-") as temporary:
        base = Path(temporary)
        program, planning = base / "main/program", base / "main/planning"
        archive = base / "archive/planning-docs-261106"
        historical = archive / "snapshot/main/planning"
        ledger = historical / "docs/需求/功能.md"
        quote = chr(96)
        write(ledger, f"## APP-03 运行\n- **占用**：{quote}src/ccwa/core/{quote}\n## APP-04 接口\n- **占用**：{quote}src/ccwa/query/{quote}\n")
        generated = feature_index.generate(archive)
        write(program / feature_index.INDEX, feature_index.serialize(generated))
        entries = feature_index.load_index(program)
        assert generated["source_kind"] == "archived"
        assert entries["APP-03"]["paths"] == ["src/ccwa/core/"]
        assert entries["APP-03"]["doc"].startswith("archive/planning-docs-261106/snapshot/")
        assert not any("title" in row or "body" in row for row in generated["features"])
        bad = copy.deepcopy(generated); bad["features"].append(bad["features"][0])
        rejects(lambda: feature_index.validate(bad))
        bad = copy.deepcopy(generated); bad["features"][0]["paths"] = ["../outside.py"]
        rejects(lambda: feature_index.validate(bad))
        bad = copy.deepcopy(generated); bad["features"] = []
        rejects(lambda: feature_index.validate(bad))
        bad = copy.deepcopy(generated); bad["source_kind"] = "current"
        rejects(lambda: feature_index.validate(bad))
        bad = copy.deepcopy(generated); bad["source_root"] = "archive/../current"
        rejects(lambda: feature_index.validate(bad))
        rejects(lambda: feature_index.load_index(base / "missing"))
        write(historical / "docs/需求/duplicate.md", "## APP-03 Duplicate\n")
        rejects(lambda: feature_index.generate(archive))
        (historical / "docs/需求/duplicate.md").unlink()
        write(ledger, ledger.read_text(encoding="utf-8") + "\nChanged historical prose.\n")
        assert feature_index.generate(archive) != generated
        rejects(lambda: feature_index.generate(planning))
        print("PASS historical IDs retain code paths and archived provenance; invalid or changed sources fail")

        bad_source = "# feature_ids: APP-99\nVALUE = 1\n"
        assert any(error["code"] == "feature_ids" for error in architecture_audit.check_source(
            "src/ccwa/core/example.py", bad_source, set(entries), set()))
        assert rules_for.ledger_hits(entries, ["src/ccwa/core/example.py"])[0][0] == "APP-03"
        report = rules_for.report(entries, ["src/ccwa/core/example.py"])
        assert "工作区 archive/planning-docs-261106/" in report and "当前需求从新概念设计展开" in report
        assert "docs/操作/开发与验证.md" in rules_for.operation_paths(["src/ccwa/core/example.py"])
        bad_text = {"docs/2_方案设计/AI_架构说明.md": quote + "src/unplanned.py" + quote + " 开发约定「不存在小节」"}
        result = planning_audit.check_texts(bad_text, program, planning, {"真实标题"}, set())
        assert not result["ok"] and result["missing_paths"] and result["guide_ref_errors"]
        rejects(lambda: planning_audit.audit(base / "absent-planning"))
        print("PASS program lookup distinguishes archived requirements from current planning")

        write(program / "docs/README.md", "# Program\n\n[Development](操作/guide.md) [Usage](使用/guide.md)\n")
        write(program / "docs/操作/guide.md", "# Development\n\n## section\n\n[Usage](../使用/guide.md)\n")
        write(program / "docs/使用/guide.md", "# Usage\n")
        isolated = base / "isolated-program"
        for rel in ("README.md", "操作/guide.md", "使用/guide.md"):
            write(isolated / "docs" / rel, (program / "docs" / rel).read_text(encoding="utf-8"))
        pages, assets = docs_sources.collect(isolated)
        assert len(pages) == 3 and not assets
        rejects(lambda: docs_sources.collect(program, base / "missing-planning"))
        write(planning / "docs/AI_文件体系.md", "# 文件体系\n\n[概念设计](1_概念设计/概念设计.md)\n")
        write(planning / "docs/1_概念设计/概念设计.md", "# 概念设计\n\n状态：用户编写。\n")
        pages, _ = docs_sources.collect(program, planning)
        assert len(pages) == 5
        assert design_audit.audit(planning)[0] == []
        assert not any(path.startswith("2_方案设计/") for path in pages)
        write(planning / "docs/旧设计.md", "# Unregistered\n")
        rejects(lambda: docs_sources.collect(program, planning))
        (planning / "docs/旧设计.md").unlink()
        write(planning / "docs/操作/collision.md", "# Wrong owner\n")
        rejects(lambda: docs_sources.collect(program, planning))
        (planning / "docs/操作/collision.md").unlink()
        print("PASS only actual registered current documents are collected; no future placeholders required")

        notices = docs_sources.archived_reports(planning)
        report_links = []
        for target, relative in notices.items():
            write(target, "# Historical document, outside the current reading site\n")
            report_links.append(f"[Historical](../../../{relative})")
        directory = "# 文件体系\n\n[概念设计](1_概念设计/概念设计.md)\n\n" + "\n".join(report_links)
        guide = planning / "docs/AI_文件体系.md"
        write(guide, directory)
        rewritten = docs_sources.remap_text(directory, guide, "AI_文件体系.md", {}, notices)
        assert rewritten.count("本阅读站不收录正文") == len(notices) and "[Historical]" not in rewritten
        target = next(iter(notices))
        target.unlink()
        rejects(lambda: docs_sources.remap_text(directory, guide, "AI_文件体系.md", {}, notices))
        write(target, "# Historical report\n")
        unknown = "[Unknown](../../../archive/unknown.md)"
        assert docs_sources.remap_text(unknown, guide, "AI_文件体系.md", {}, notices) == unknown
        assert design_audit.audit(planning)[0] == []
        print("PASS registered archive links become location notices; missing or unknown targets remain errors")

        scheme = planning / "docs/2_方案设计/AI_运行方案.md"
        write(scheme, "# 运行方案\n\n[Developer](../../../program/docs/操作/guide.md#section)\n[Demo](../assets/demo.html)\n")
        write(planning / "docs/assets/demo.html", '<link rel="stylesheet" href="palette.css"><p>Demo</p>')
        write(planning / "docs/assets/palette.css", '@font-face{font-family:test;src:url("fonts/test.woff2")}')
        write(planning / "docs/assets/fonts/test.woff2", "fixture font")
        pages, assets = docs_sources.collect(program, planning)
        mapping = {path.resolve(): rel for rel, path in {**pages, **assets}.items()}
        rewritten = docs_sources.remap_text(scheme.read_text(encoding="utf-8"), scheme, "2_方案设计/AI_运行方案.md", mapping)
        assert "../操作/guide.md#section" in unquote(rewritten) and "../../../program" not in rewritten
        assert design_audit.audit(planning)[0] == []

        original_root, original_nav = build_docs.ROOT, build_docs.NAV
        build_docs.ROOT = program
        build_docs.NAV = [("程序文档", [("README.md", "Program")]),
                          ("开发操作", [("操作/guide.md", "Development")]),
                          ("使用（0.5）", [("使用/guide.md", "Usage")])]
        try:
            build_docs.build()
            standalone = program / "build/docs"
            assert docs_links_audit.audit(standalone)["ok"]
            assert not (standalone / "1_概念设计").exists()
            build_docs.build(planning)
            combined = program / "build/workspace-docs"
            result = docs_links_audit.audit(combined)
            assert result["ok"], result
            assert (combined / "assets/fonts/test.woff2").is_file()
            directory_html = combined / "AI_文件体系.html"
            html = directory_html.read_text(encoding="utf-8")
            assert "本阅读站不收录正文" in html
            assert "2_方案设计/AI_运行方案.html" in unquote(html)
            assert "AI_业务分析.html" not in unquote(html)
            assert not (combined / "archive").exists()
            write(directory_html, html + '<a href="../../../archive/unknown.md">Unknown</a>')
            assert not docs_links_audit.audit(combined)["ok"]
            write(directory_html, html)
            (combined / "assets/fonts/test.woff2").unlink()
            broken = docs_links_audit.audit(combined)
            assert not broken["ok"] and any(item.get("origin") == "CSS 资源" for item in broken["errors"])
        finally:
            build_docs.ROOT, build_docs.NAV = original_root, original_nav
        print("PASS generated sites resolve current pages and resources without including archived or future pages")

        command = [sys.executable, str(ROOT / "tools/checks/design_audit.py")]
        process = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert process.returncode != 0 and "--planning-root" in process.stderr
        assert not any(cmd[1:2] == ["tools/checks/design_audit.py"] and "--self-test" not in cmd
                       for _, cmd, _ in verify_all.STEPS)
        process = subprocess.run([sys.executable, str(ROOT / "tools/checks/verify_all.py"),
                                  "--list", "--planning-root", str(planning)],
                                 capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert process.returncode == 0, process.stderr
        assert "feature_index.py --planning-root" not in process.stdout
        assert "feature_index.py --archive-root" not in process.stdout
        print("PASS current planning checks do not silently read archived requirements")
    print("Document ownership self-test: all cases passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        raise SystemExit(1)
