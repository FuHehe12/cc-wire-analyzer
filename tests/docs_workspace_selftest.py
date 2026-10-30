"""Document ownership regression: standalone program, explicit planning, no product services."""
from __future__ import annotations

import copy
import json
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
        ledger = planning / "docs/需求/功能.md"
        write(ledger, "## APP-03 运行\n- **占用**：`src/ccwa/core/`\n## APP-04 接口\n- **占用**：`src/ccwa/query/`\n")
        generated = feature_index.generate(planning)
        write(program / feature_index.INDEX, feature_index.serialize(generated))
        entries = feature_index.load_index(program)
        assert entries["APP-03"]["paths"] == ["src/ccwa/core/"]
        assert not any("title" in row or "body" in row for row in generated["features"])
        print("PASS generated index carries IDs, paths and provenance without requirement bodies")
        bad = copy.deepcopy(generated); bad["features"].append(bad["features"][0])
        rejects(lambda: feature_index.validate(bad))
        bad = copy.deepcopy(generated); bad["features"][0]["paths"] = ["../outside.py"]
        rejects(lambda: feature_index.validate(bad))
        bad = copy.deepcopy(generated); bad["features"] = []
        rejects(lambda: feature_index.validate(bad))
        rejects(lambda: feature_index.load_index(base / "missing"))
        write(planning / "docs/需求/duplicate.md", "## APP-03 Duplicate\n")
        rejects(lambda: feature_index.generate(planning))
        (planning / "docs/需求/duplicate.md").unlink()
        write(ledger, ledger.read_text(encoding="utf-8") + "\nChanged requirement text.\n")
        assert feature_index.generate(planning) != generated
        print("PASS missing, empty, duplicated and escaping indexes fail; changed prose invalidates provenance")
        bad_source = "# feature_ids: APP-99\nVALUE = 1\n"
        assert any(error["code"] == "feature_ids" for error in architecture_audit.check_source(
            "src/ccwa/core/example.py", bad_source, set(entries), set()))
        rule = {"doc": "rule.md", "title": "rule", "fields": {field: "value" for field in rules_for.FIELDS},
                "paths": [], "ids": ["APP-99"], "everything": False}
        assert rules_for.check([rule], {key: value["paths"] for key, value in entries.items()})
        print("PASS architecture and developer-rule checks still reject unknown IDs")
        bad_text = {"docs/设计/example.md": "`src/unplanned.py` 开发约定" + "「不存在小节」"}
        result = planning_audit.check_texts(bad_text, program, planning, {"真实标题"}, set())
        assert not result["ok"] and result["missing_paths"] and result["guide_ref_errors"]
        assert result["missing_paths"][0]["path"] == "src/unplanned.py"
        rejects(lambda: planning_audit.audit(base / "absent-planning"))
        print("PASS explicit planning rejects missing source paths, nonexistent rule headings and absent materials")

        write(program / "docs/README.md", "# Program\n\n[Development](开发/guide.md) [Usage](使用/guide.md)\n")
        write(program / "docs/开发/guide.md", "# Development\n\n[Usage](../使用/guide.md)\n")
        write(program / "docs/使用/guide.md", "# Usage\n")
        # An absent neighboring planning tree must not prevent standalone selection.
        isolated = base / "isolated-program"
        for rel in ("README.md", "开发/guide.md", "使用/guide.md"):
            write(isolated / "docs" / rel, (program / "docs" / rel).read_text(encoding="utf-8"))
        pages, assets = docs_sources.collect(isolated)
        assert len(pages) == 3 and not assets and "总览.md" not in pages
        rejects(lambda: docs_sources.collect(program, base / "missing-planning"))
        print("PASS standalone program needs no planning tree; explicit missing planning fails")

        notices = docs_sources.archived_reports(planning)
        report_links = []
        for target, relative in notices.items():
            write(target, "# Historical report, not a current design\n")
            report_links.append(f"[Historical](../../../{relative})")
        directory = "# Planning directory\n\n" + "\n".join(report_links)
        write(planning / "docs/README.md", directory)
        rewritten = docs_sources.remap_text(directory, planning / "docs/README.md", "README.md", {}, notices)
        assert rewritten.count("本阅读站不收录正文") == 2 and "[Historical]" not in rewritten
        target = next(iter(notices))
        target.unlink()
        rejects(lambda: docs_sources.remap_text(directory, planning / "docs/README.md", "README.md", {}, notices))
        write(target, "# Historical report\n")
        unknown = "[Unknown](../../../archive/unknown.md)"
        assert docs_sources.remap_text(unknown, planning / "docs/README.md", "README.md", {}, notices) == unknown
        print("PASS only the two existing archived reports become location notices; missing or unknown links remain errors")

        write(planning / "docs/总览.md", "# Overview\n\n[Design](设计/overview.md)\n")
        write(planning / "docs/设计/overview.md", "# Design\n\n[Developer](../../../program/docs/开发/guide.md#section)\n")
        write(planning / "docs/设计/prototypes/demo.html", '<link rel="stylesheet" href="palette.css"><p>Demo</p>')
        write(planning / "docs/设计/prototypes/palette.css", '@font-face{font-family:test;src:url("../../assets/fonts/test.woff2")}')
        write(planning / "docs/assets/fonts/test.woff2", 'fixture font')
        pages, assets = docs_sources.collect(program, planning)
        mapping = {path.resolve(): rel for rel, path in {**pages, **assets}.items()}
        source = planning / "docs/设计/overview.md"
        rewritten = docs_sources.remap_text(source.read_text(encoding="utf-8"), source, "设计/overview.md", mapping)
        assert "../开发/guide.md#section" in unquote(rewritten) and "../../../program" not in rewritten
        write(planning / "docs/开发/collision.md", "# Wrong owner\n")
        rejects(lambda: docs_sources.collect(program, planning))
        (planning / "docs/开发/collision.md").unlink()
        print("PASS explicit combined sources remap cross-object links and reject wrong ownership")

        original_root, original_nav = build_docs.ROOT, build_docs.NAV
        build_docs.ROOT = program
        build_docs.NAV = [("从这里开始", [("总览.md", "Overview"), ("README.md", "Directory")]),
                          ("需求（功能台账）", [("需求/功能.md", "Requirements")]),
                          ("设计", [("设计/overview.md", "Design")]),
                          ("开发约定", [("开发/guide.md", "Development")]),
                          ("使用（0.5）", [("使用/guide.md", "Usage")])]
        try:
            build_docs.build()
            standalone = program / "build/docs"
            assert docs_links_audit.audit(standalone)["ok"]
            assert not (standalone / "设计").exists()
            build_docs.build(planning)
            combined = program / "build/workspace-docs"
            result = docs_links_audit.audit(combined)
            assert result["ok"], result
            assert (combined / "assets/fonts/test.woff2").is_file()
            directory_html = combined / "README.html"
            html = directory_html.read_text(encoding="utf-8")
            assert "Planning directory" in html and "本阅读站不收录正文" in html
            assert not (combined / "archive").exists()
            write(directory_html, html + '<a href="../../../archive/unknown.md">Unknown</a>')
            assert not docs_links_audit.audit(combined)["ok"]
            write(directory_html, html)
            (combined / "assets/fonts/test.woff2").unlink()
            broken = docs_links_audit.audit(combined)
            assert not broken["ok"] and any(item.get("origin") == "CSS 资源" for item in broken["errors"])
        finally:
            build_docs.ROOT, build_docs.NAV = original_root, original_nav
        print("PASS both generated sites resolve links; missing prototype font is detected")

        design_root = base / "complete-planning"
        write(design_root / "docs/需求/功能.md", "## APP-03 Application\n")
        for name in design_audit.DESIGNS:
            write(design_root / "docs/设计" / (name + ".md"), "# " + name + "\n" + "正文" * 600)
        write(design_root / "docs/设计/工程与实施.md", "| APP-03 | app |\n" + "正文" * 600)
        public = "### 读取接口\n| steps.list | `/api/steps` | rows |\n### 操作接口\n| ui.config.save | `/api/ui/config` | form |\n## 六、权限\n"
        write(design_root / "docs/设计/公共接口.md", public + "正文" * 600)
        svg = '<svg xmlns="http://www.w3.org/2000/svg" width="720"><title>x</title><desc>x</desc></svg>'
        for name in design_audit.NEW_FIGURES:
            write(design_root / "docs/assets" / (name + ".svg"), svg)
        assert design_audit.audit(design_root)[0] == []
        (design_root / "docs/设计/前端实现.md").unlink()
        write(design_root / "docs/assets/模块依赖.svg", "<broken>")
        errors, _ = design_audit.audit(design_root)
        assert any("前端实现" in error for error in errors) and any("SVG XML" in error for error in errors)
        command = [sys.executable, str(ROOT / "tools/checks/design_audit.py")]
        process = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert process.returncode != 0 and "--planning-root" in process.stderr
        assert not any(cmd[1:2] == ["tools/checks/design_audit.py"] and "--self-test" not in cmd
                       for _, cmd, _ in verify_all.STEPS)
        print("PASS missing design and invalid SVG fail; CI does not silently inspect optional planning")
    print("Document ownership self-test: all cases passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        raise SystemExit(1)
