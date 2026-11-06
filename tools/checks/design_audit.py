"""检查当前规划的文档体系、实际正文和本地链接。

概念设计由用户编写；未开始的方案文档不要求占位或达到固定字数。
本检查不读取旧规划归档，也不把文档结构检查当作设计评审。
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/build"))
from docs_sources import archived_reports, planning_documents

LINK = re.compile(r"!?\[[^\]\n]*\]\((<[^>\n]+>|[^)\s]+)(?:\s+[\"'][^)\n]*[\"'])?\)")


def link_errors(pages: dict[str, Path], planning: Path) -> list[str]:
    errors = []
    docs = (planning / "docs").resolve()
    program_docs = (planning.parent / "program/docs").resolve()
    historical = archived_reports(planning)
    for name, source in pages.items():
        text = source.read_text(encoding="utf-8")
        for match in LINK.finditer(text):
            href = unquote(match[1].strip("<>"))
            parsed = urlsplit(href)
            if parsed.scheme or href.startswith("//"):
                continue
            target = (source.parent / parsed.path if parsed.path else source).resolve()
            is_archive_notice = name == "AI_文件体系.md" and target in historical and not parsed.fragment
            if not (target.is_relative_to(docs) or target.is_relative_to(program_docs) or is_archive_notice):
                errors.append(f"{name} → {href}（不属于当前阅读站或已登记归档入口）")
            elif not target.is_file():
                errors.append(f"{name} → {href}（文件不存在）")
            elif parsed.fragment and target.suffix == ".md":
                headings = re.findall(r"^#{1,6}\s+(.+)$", target.read_text(encoding="utf-8"), re.M)
                anchors = {re.sub(r"[^\w\u4e00-\u9fff -]", "", h.lower()).replace(" ", "-") for h in headings}
                if parsed.fragment not in anchors:
                    errors.append(f"{name} → {href}（章节不存在）")
    return errors


def svg_errors(text: str) -> list[str]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [f"SVG XML 无法解析：{exc}"]
    errors = []
    tag = lambda element: element.tag.rsplit("}", 1)[-1]
    if tag(root) != "svg":
        errors.append("配图不是 SVG")
    names = {tag(element) for element in root.iter()}
    if not {"title", "desc"} <= names:
        errors.append("SVG 缺少 title 或 desc")
    if "script" in names or "foreignObject" in names:
        errors.append("SVG 含可执行或嵌入 HTML 内容")
    for element in root.iter():
        for key, value in element.attrib.items():
            key = key.rsplit("}", 1)[-1].lower()
            if key.startswith("on") or (key == "href" and not value.startswith("#")):
                errors.append("SVG 含事件处理器或外部资源")
    return errors


def audit(planning_root: Path) -> tuple[list[str], dict]:
    planning = planning_root.resolve()
    pages = planning_documents(planning)
    errors = []
    for name, source in pages.items():
        if not re.search(r"^#\s+\S", source.read_text(encoding="utf-8"), re.M):
            errors.append(f"正文缺少标题：{name}")
    errors.extend(link_errors(pages, planning))
    figures = list((planning / "docs").rglob("*.svg"))
    for figure in figures:
        if not figure.resolve().is_relative_to(planning / "docs"):
            errors.append(f"配图越界：{figure.name}")
            continue
        errors.extend(f"{figure.name}：{error}" for error in svg_errors(figure.read_text(encoding="utf-8")))
    return errors, {"documents": len(pages), "figures": len(figures)}


def self_test() -> None:
    with tempfile.TemporaryDirectory(prefix="ccwa-planning-structure-") as temporary:
        planning = Path(temporary) / "main/planning"
        docs = planning / "docs"
        concept = docs / "1_概念设计/概念设计.md"
        concept.parent.mkdir(parents=True)
        concept.write_text("# 概念设计\n\n状态：由用户编写。\n", encoding="utf-8")
        guide = docs / "AI_文件体系.md"
        guide.write_text("# 文件体系\n\n[概念设计](1_概念设计/概念设计.md)\n", encoding="utf-8")
        assert audit(planning)[0] == []
        print("PASS 两份真实入口即可检查，不要求未开始的方案或固定字数")
        guide.write_text("# 文件体系\n[错误](missing.md)\n", encoding="utf-8")
        assert any("文件不存在" in error for error in audit(planning)[0])
        guide.write_text("# 文件体系\n[错误章节](1_概念设计/概念设计.md#不存在)\n", encoding="utf-8")
        assert any("章节不存在" in error for error in audit(planning)[0])
        concept.write_text("没有文档标题", encoding="utf-8")
        assert any("缺少标题" in error for error in audit(planning)[0])
        print("PASS 断链、错误章节和缺标题会失败")
        extra = docs / "旧设计.md"
        extra.write_text("# 未登记正文\n", encoding="utf-8")
        try:
            audit(planning)
        except ValueError as exc:
            assert "未登记" in str(exc)
        else:
            raise AssertionError("未登记正文必须失败")
        extra.unlink()
        concept.unlink()
        try:
            audit(planning)
        except ValueError as exc:
            assert "缺少入口" in str(exc)
        else:
            raise AssertionError("缺少入口必须失败")
        print("PASS 未登记正文和缺少入口会失败")
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="960"><title>图</title><desc>关系图</desc></svg>'
    assert not svg_errors(svg)
    for wrong in ("<svg>", "<svg/>", svg.replace("<desc>关系图</desc>", ""),
                  svg.replace("</svg>", "<script>run()</script></svg>"),
                  svg.replace("</svg>", "<foreignObject/></svg>"),
                  svg.replace("width=", 'onclick="run()" width='),
                  svg.replace("</svg>", '<image href="https://example.invalid/image"/></svg>')):
        assert svg_errors(wrong), wrong
    print("PASS SVG 任意宽度可用；损坏XML、缺描述、脚本、事件和外部资源会失败")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--planning-root", type=Path)
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not args.planning_root:
        parser.error("检查当前规划必须明确指定 --planning-root")
    try:
        errors, counts = audit(args.planning_root)
    except (OSError, ValueError) as exc:
        print(f"当前规划检查无法执行：{exc}", file=sys.stderr)
        return 1
    print("当前规划结构：" + "、".join(f"{key}={value}" for key, value in counts.items()))
    if errors:
        print("\n".join(f"FAIL {error}" for error in errors))
        return 1
    print("结构与链接检查通过；概念设计内容由用户编写。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
