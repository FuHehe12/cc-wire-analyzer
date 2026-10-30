"""Explicit source selection for program and combined workspace documentation.

No adjacent workspace discovery. The combined site is a generated reading view;
source Markdown and assets remain owned by their respective maintenance objects.
"""
from __future__ import annotations

import posixpath
import re
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

PROGRAM_GROUPS = {"开发约定", "使用（0.5）", "旧版参考（0.4.43）"}
PROGRAM_DIRS = {"开发", "使用"}
PLANNING_DIRS = {"需求", "设计", "参考", "测试"}
ASSET_SUFFIXES = {".html", ".css", ".js", ".mjs"}


def collect(program: Path, planning: Path | None = None) -> tuple[dict[str, Path], dict[str, Path]]:
    pages: dict[str, Path] = {}
    assets: dict[str, Path] = {}
    roots = [(program.resolve() / "docs", False)]
    if planning is not None:
        roots.append((planning.resolve() / "docs", True))
    for folder, is_planning in roots:
        if not folder.is_dir():
            raise ValueError(f"指定文档源不存在：{folder}")
        for source in sorted(folder.rglob("*")):
            if not source.is_file():
                continue
            if not source.resolve().is_relative_to(folder.resolve()):
                raise ValueError(f"文档源越界：{source}")
            relative = source.relative_to(folder).as_posix()
            category = relative.split("/")[0]
            if source.suffix == ".md":
                if relative == "README.md":
                    if planning is not None and not is_planning:
                        continue  # Combined navigation uses the planning directory guide.
                elif is_planning:
                    if category not in PLANNING_DIRS and relative != "总览.md":
                        raise ValueError(f"规划目录中尚未分类的文档：{source}")
                elif category not in PROGRAM_DIRS:
                    raise ValueError(f"程序文档目录仍混有规划材料：{source}")
                if relative in pages:
                    raise ValueError(f"两处文档占用同一生成路径：{relative}")
                pages[relative] = source
            elif category == "assets" or source.suffix.lower() in ASSET_SUFFIXES:
                if relative in assets:
                    raise ValueError(f"两处资源占用同一生成路径：{relative}")
                assets[relative] = source
    if not any(p.startswith("开发/") for p in pages) or not any(p.startswith("使用/") for p in pages):
        raise ValueError("程序文档缺开发或使用正文")
    if planning is not None and "总览.md" not in pages:
        raise ValueError("完整阅读站缺 planning/docs/总览.md")
    return pages, assets


def navigation(full_nav: list, workspace: bool) -> list:
    if workspace:
        return [(group, list(items)) for group, items in full_nav]
    return [("从这里开始", [("README.md", "程序文档")])] + [
        (group, list(items)) for group, items in full_nav if group in PROGRAM_GROUPS]


def remap_reference(value: str, source: Path, output: str, mappings: dict[Path, str]) -> str:
    if not value or value.startswith(("#", "//")):
        return value
    parsed = urlsplit(value)
    if parsed.scheme or not parsed.path:
        return value
    if parsed.path.startswith("/"):
        return value
    target = (source.parent / unquote(parsed.path)).resolve()
    logical = mappings.get(target)
    if logical is None:
        return value  # Unknown local targets stay visible to the generated-site link check.
    rewritten = posixpath.relpath(logical, posixpath.dirname(output) or ".")
    return urlunsplit(("", "", quote(rewritten, safe="/._-"), parsed.query, parsed.fragment))


def archived_reports(planning: Path) -> dict[Path, str]:
    """Only the two completed reports moved by 261030_工程文档归属拆分.

    Their originals remain in the workspace archive, outside this reading site.
    This explicit list must never hide other missing or out-of-site links.
    """
    workspace = planning.resolve().parent.parent
    relative_paths = (
        "archive/legacy-reports-261030/docs/测试/0.5验收记录.md",
        "archive/legacy-reports-261030/docs/参考/通信过程分析独立性验证.md",
    )
    return {(workspace / relative).resolve(): relative for relative in relative_paths}


def remap_text(text: str, source: Path, output: str, mappings: dict[Path, str],
               archived: dict[Path, str] | None = None) -> str:
    def markdown(match):
        value = match[2]
        # Retain optional Markdown title and angle brackets; only relocate its URL.
        angle = value.startswith("<") and ">" in value
        if angle:
            end = value.index(">")
            url, tail = value[1:end], value[end + 1:]
        else:
            split = re.match(r"(.*?)(\s+[\"'][^\n]*[\"'])?$", value)
            url, tail = split[1], split[2] or ""
        parsed = urlsplit(url)
        if archived and not match[1].startswith("!") and not parsed.scheme and not parsed.query and not parsed.fragment:
            target = (source.parent / unquote(parsed.path)).resolve()
            if target in archived:
                if not target.is_file():
                    raise ValueError(f"已登记的归档报告不存在：{target}")
                label = match[1][1:-2]
                return f"{label}（历史材料，工作区位置：`{archived[target]}`；本阅读站不收录正文）"
        rewritten = remap_reference(url, source, output, mappings)
        if angle:
            rewritten = "<" + rewritten + ">"
        return match[1] + rewritten + tail + match[3]
    text = re.sub(r"(!?\[[^\]\n]*\]\()([^\n)]*)(\))", markdown, text)
    def attribute(match):
        return match[1] + remap_reference(match[3], source, output, mappings) + match[2]
    return re.sub(r"((?:href|src)\s*=\s*([\"']))(.*?)\2", attribute, text, flags=re.I)
