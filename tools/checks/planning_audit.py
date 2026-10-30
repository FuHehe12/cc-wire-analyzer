"""Explicit planning checks that remain outside standalone program CI.

Checks declared source paths and developer-rule references; it does not claim
that planned interfaces already exist in the running program.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

import doc_audit

ROOT = Path(__file__).resolve().parents[2]
SOURCE_PATH = re.compile(r"`((?:src|tests|tools|docs)/[A-Za-z0-9_./-]+\.(?:py|md|html))`")


def source_exists(relative: str, program: Path, planning: Path) -> bool:
    base = program
    if relative.startswith("docs/") and not relative.startswith(("docs/开发/", "docs/使用/")):
        base = planning
    target = (base / relative).resolve()
    return target.is_relative_to(base.resolve()) and target.exists()


def check_texts(texts: dict[str, str], program: Path, planning: Path,
                guide_names: set[str], ignored: set[str]) -> dict:
    missing = []
    for name, text in texts.items():
        for match in SOURCE_PATH.finditer(text):
            relative = match[1]
            # Keep the existing exact document/path exception, never exempt an
            # entire design page just because it describes future behavior.
            if (not source_exists(relative, program, planning)
                    and relative not in ignored
                    and relative not in doc_audit.PLANNED_PATHS.get(name, set())):
                missing.append({"doc": "planning/" + name, "path": relative})
    references = doc_audit._check_guide_refs(texts, guide_names)
    planned = doc_audit._planned_path_errors(texts)
    return {"ok": not (missing or references or planned), "documents": len(texts),
            "missing_paths": missing, "guide_ref_errors": references,
            "planned_path_errors": planned,
            "scope": "显式 planning 文本中的源码路径和开发约定引用；不把拟议接口当成已实现接口"}


def audit(planning_root: Path) -> dict:
    planning_root = planning_root.resolve()
    docs = planning_root / "docs"
    for category in ("需求", "设计", "参考", "测试"):
        if not list((docs / category).glob("*.md")):
            raise ValueError(f"指定 planning 缺少 {category} 正文：{docs / category}")
    if not (docs / "总览.md").is_file():
        raise ValueError(f"指定 planning 缺少总览：{docs}")
    texts = {}
    for path in sorted(docs.rglob("*.md")):
        if not path.resolve().is_relative_to(planning_root):
            raise ValueError(f"规划文档越界：{path}")
        texts[path.relative_to(planning_root).as_posix()] = path.read_text(encoding="utf-8")
    candidates = sorted({match[1] for text in texts.values() for match in SOURCE_PATH.finditer(text)
                         if not source_exists(match[1], ROOT, planning_root)})
    ignored = doc_audit._git_ignored(candidates) if candidates else set()
    names = doc_audit._guide_heading_names(doc_audit._guide_all_text())
    return check_texts(texts, ROOT, planning_root, names, ignored)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--planning-root", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        result = audit(args.planning_root)
    except (OSError, ValueError) as exc:
        print(f"规划正文检查无法执行：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"规划正文：{result['documents']} 篇；{result['scope']}")
        for group in ("missing_paths", "guide_ref_errors", "planned_path_errors"):
            for error in result[group]:
                print(f"FAIL {error}")
        print("通过" if result["ok"] else "失败")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
