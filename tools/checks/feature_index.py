"""Small generated feature/path index; full requirements belong to planning.

Generate: python tools/checks/feature_index.py --planning-root <planning> --write
Verify:   python tools/checks/feature_index.py [--planning-root <planning>]
An omitted planning root validates only the committed index, not its freshness.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
INDEX = Path("tools/checks/data/feature-index.json")
ID = re.compile(r"(?:REC|PRO|SEQ|TOOL|CON|APP|NFR)-\d{2,}")
BLOCK = re.compile(r"^## ([A-Z]{2,4}-\d{2,})[ \t]*(.*?)\n(.*?)(?=^## |\Z)", re.M | re.S)


def relative_path(value: str) -> bool:
    return bool(value and "\\" not in value and ":" not in value
                and not value.startswith("/") and ".." not in PurePosixPath(value).parts)


def validate(data: dict) -> dict[str, dict]:
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("功能索引格式不支持")
    rows = data.get("features")
    sources = data.get("sources")
    if not isinstance(rows, list) or not rows or not isinstance(sources, list) or not sources:
        raise ValueError("功能索引或来源清单为空")
    source_names = set()
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("功能索引来源格式错误")
        name = source.get("path", "")
        if not relative_path(name) or name in source_names or not re.fullmatch(r"[a-f0-9]{64}", source.get("sha256", "")):
            raise ValueError("功能索引来源路径重复、越界或缺少校验值")
        source_names.add(name)
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("功能索引条目格式错误")
        ident, paths = row.get("id", ""), row.get("paths")
        if not ID.fullmatch(ident) or ident in result:
            raise ValueError(f"功能编号无效或重复：{ident}")
        if row.get("document") not in source_names:
            raise ValueError(f"功能编号缺少台账来源：{ident}")
        if not isinstance(paths, list) or any(not isinstance(p, str) or not relative_path(p) for p in paths):
            raise ValueError(f"功能编号的代码路径无效：{ident}")
        if len(paths) != len(set(paths)):
            raise ValueError(f"功能编号的代码路径重复：{ident}")
        result[ident] = {"doc": row["document"], "paths": paths}
    return result


def load_index(root: Path = ROOT) -> dict[str, dict]:
    path = root / INDEX
    if not path.is_file():
        raise ValueError(f"缺少功能索引：{path}；不能跳过功能编号检查")
    return validate(json.loads(path.read_text(encoding="utf-8")))


def generate(planning_root: Path) -> dict:
    planning_root = planning_root.resolve()
    folder = planning_root / "docs/需求"
    files = sorted(folder.glob("*.md"))
    if not files:
        raise ValueError(f"明确指定的 planning 缺少完整需求台账：{folder}")
    sources, rows = [], []
    seen = set()
    for path in files:
        if not path.resolve().is_relative_to(planning_root):
            raise ValueError(f"台账指向 planning 以外：{path}")
        raw = path.read_bytes()
        name = path.relative_to(planning_root).as_posix()
        sources.append({"path": name, "sha256": hashlib.sha256(raw).hexdigest()})
        text = raw.decode("utf-8-sig").replace("\r\n", "\n")
        for match in BLOCK.finditer(text):
            ident = match[1]
            if ident in seen:
                raise ValueError(f"需求台账重复编号：{ident}")
            seen.add(ident)
            occupation = re.search(r"^- \*\*占用\*\*：(.*)$", match[3], re.M)
            paths = re.findall(r"`([^`]+)`", occupation[1] if occupation else "")
            paths = sorted(set(p.replace("\\", "/") for p in paths if "/" in p or p.endswith(".py")))
            rows.append({"id": ident, "document": name, "paths": paths})
    data = {"schema_version": 1, "sources": sources, "features": sorted(rows, key=lambda row: row["id"])}
    validate(data)
    return data


def serialize(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--planning-root", type=Path)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    if args.write and not args.planning_root:
        parser.error("--write 必须明确指定 --planning-root")
    try:
        if args.planning_root:
            expected = serialize(generate(args.planning_root))
            path = ROOT / INDEX
            if args.write:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(expected, encoding="utf-8", newline="\n")
            elif not path.is_file() or path.read_text(encoding="utf-8") != expected:
                raise ValueError("功能索引与 planning 完整台账不一致；核对后显式 --write 重新生成")
        entries = load_index()
    except (OSError, ValueError, TypeError) as exc:
        print(f"功能索引检查失败：{exc}", file=sys.stderr)
        return 1
    scope = "已核对完整台账" if args.planning_root else "仅核对索引结构；未验证 planning 当前内容"
    print(f"功能索引：{len(entries)} 个编号，{scope}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
