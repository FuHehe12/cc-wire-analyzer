"""Explicit source selection for program and combined workspace documentation.

No adjacent workspace discovery. The combined site is a generated reading view;
source Markdown and assets remain owned by their respective maintenance objects.
"""
from __future__ import annotations

import posixpath
import re
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

PROGRAM_DIRS = {"操作", "使用"}
PLANNING_GROUPS = (
    ("文件体系", (("AI_文件体系.md", "文件体系"),)),
    ("概念设计", (("1_概念设计/概念设计.md", "概念设计"),)),
    ("方案设计", tuple((f"2_方案设计/AI_{name}.md", name) for name in (
        "业务分析", "设计原则与需求", "运行方案", "架构说明", "人机界面", "开发与验证"))),
    ("Agent 接入", tuple((f"2_方案设计/接入/AI_{name}.md", name.replace("_", " ")) for name in (
        "通用接入方法", "Claude_Code接入", "OpenCode接入", "dsh接入", "pi接入", "Codex接入"))),
)
PLANNING_REQUIRED = {"AI_文件体系.md", "1_概念设计/概念设计.md"}
ASSET_SUFFIXES = {".html", ".css", ".js", ".mjs"}


def planning_documents(planning: Path) -> dict[str, Path]:
    """Collect the current document system; later scheme documents are optional."""
    folder = planning.resolve() / "docs"
    if not folder.is_dir():
        raise ValueError(f"指定规划文档源不存在：{folder}")
    registered = {relative for _, items in PLANNING_GROUPS for relative, _ in items}
    pages = {}
    for source in sorted(folder.rglob("*.md")):
        if not source.resolve().is_relative_to(folder):
            raise ValueError(f"规划文档源越界：{source}")
        relative = source.relative_to(folder).as_posix()
        if relative not in registered:
            raise ValueError(f"未登记的当前规划正文：{relative}")
        pages[relative] = source
    missing = sorted(PLANNING_REQUIRED - pages.keys())
    if missing:
        raise ValueError(f"当前规划缺少入口：{', '.join(missing)}")
    return pages


def collect(program: Path, planning: Path | None = None) -> tuple[dict[str, Path], dict[str, Path]]:
    pages: dict[str, Path] = {}
    assets: dict[str, Path] = {}
    roots = [(program.resolve() / "docs", False)]
    if planning is not None:
        planning_documents(planning)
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
                if not is_planning and relative != "README.md" and category not in PROGRAM_DIRS:
                    raise ValueError(f"程序文档目录仍混有规划材料：{source}")
                if relative in pages:
                    raise ValueError(f"两处文档占用同一生成路径：{relative}")
                pages[relative] = source
            elif category == "assets" or source.suffix.lower() in ASSET_SUFFIXES:
                if relative in assets:
                    raise ValueError(f"两处资源占用同一生成路径：{relative}")
                assets[relative] = source
    if not any(p.startswith("操作/") for p in pages) or not any(p.startswith("使用/") for p in pages):
        raise ValueError("程序文档缺操作或使用正文")
    return pages, assets


def navigation(program_nav: list, pages: dict[str, Path], workspace: bool) -> list:
    nav = []
    if workspace:
        for group, items in PLANNING_GROUPS:
            present = [(relative, title) for relative, title in items if relative in pages]
            if present:
                nav.append((group, present))
    return nav + [(group, list(items)) for group, items in program_nav]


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
    """Explicit historical entry points, never included as current design pages.

    Their originals remain in the workspace archive, outside this reading site.
    This explicit list must never hide other missing or out-of-site links.
    """
    workspace = planning.resolve().parent.parent
    relative_paths = (
        "archive/legacy-reports-261030/docs/测试/0.5验收记录.md",
        "archive/legacy-reports-261030/docs/参考/通信过程分析独立性验证.md",
        "archive/planning-docs-261106/CLAUDE.md",
        "archive/planning-docs-261106/snapshot/main/planning/docs/README.md",
        "archive/planning-docs-261106/snapshot/main/planning/docs/总览.md",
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
