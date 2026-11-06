#!/usr/bin/env python3
"""按改动路径定位现有程序的历史功能编号、归档原需求和当前操作入口。

不带文件参数时使用 Git 未提交变化；--check 检查索引和操作文档完整性。
独立代码检出不需要 planning 或私有 CLAUDE.md，不声称已核对规划正文。
"""
from __future__ import annotations
import argparse
from pathlib import Path
import subprocess
import sys
from feature_index import load_index

ROOT = Path(__file__).resolve().parents[2]
OPERATIONS = {
    "docs/操作/开发与验证.md": ("全部改动",),
    "docs/操作/发布与恢复.md": ("tools/build/", ".github/", "src/ccwa/app/update", "src/ccwa/app/desktop_update", "src/ccwa/entry.py", "RELEASE_NOTES.md"),
    "docs/操作/维护记录.md": ("全部改动",),
}


def _norm(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def ledger_hits(entries: dict[str, dict], files: list[str]) -> list[tuple[str, dict, list[str]]]:
    return [(key, entry, hits) for key, entry in entries.items()
            if (hits := [f for f in files if any(_norm(f).startswith(_norm(p))
                         for p in entry["paths"] if _norm(p))])]


def operation_paths(files: list[str]) -> list[str]:
    return [path for path, prefixes in OPERATIONS.items()
            if "全部改动" in prefixes or any(_norm(f).startswith(prefix) for f in files for prefix in prefixes)]


def check(root: Path = ROOT) -> list[str]:
    from doc_audit import document_errors
    return document_errors(root)


def changed_files() -> list[str]:
    result = []
    for args in (("diff", "--name-only", "HEAD"), ("ls-files", "--others", "--exclude-standard")):
        process = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=ROOT,
                                 capture_output=True, text=True, encoding="utf-8")
        if process.returncode:
            raise ValueError("无法读取 Git 改动，请显式提供文件路径：" + process.stderr.strip())
        result.extend(process.stdout.splitlines())
    return sorted(set(result))


def report(entries: dict[str, dict], files: list[str]) -> str:
    lines = ["历史功能定位，来源为旧规划归档；当前需求从新概念设计展开："]
    for key, entry, hits in ledger_hits(entries, files):
        lines.append(f"- {key}：工作区 {entry['doc']}；涉及 {', '.join(hits[:3])}")
    if len(lines) == 1:
        lines.append("- 没有索引条目覆盖所列路径。")
    lines.append("\n这次任务的操作入口：")
    lines.extend("- " + path for path in operation_paths(files))
    lines.append("本机维护约定见项目 CLAUDE.md；公开检出可从 CONTRIBUTING.md 开始。")
    return "\n".join(lines)


def self_test() -> bool:
    import tempfile
    entries = {"APP-03": {"doc": "archive/example/snapshot/main/planning/docs/需求/客户端接入与软件自身.md", "paths": ["src/ccwa/app/"]}}
    assert ledger_hits(entries, ["src\\ccwa\\app\\runtime.py"])[0][0] == "APP-03"
    assert not ledger_hits(entries, ["src/ccwa/proxy/forward.py"])
    assert "docs/操作/发布与恢复.md" in operation_paths(["tools/build/build.py"])
    assert "docs/操作/发布与恢复.md" not in operation_paths(["src/ccwa/proxy/forward.py"])
    assert "工作区 archive/example/" in report(entries, ["src/ccwa/app/runtime.py"])
    with tempfile.TemporaryDirectory() as directory:
        assert check(Path(directory)), "缺文档不能静默通过"
    load_index(ROOT)
    print("任务入口自测通过：索引匹配、Windows 路径、任务入口与缺失文档均已核对。")
    return True


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*")
    parser.add_argument("--check", action="store_true", help="检查索引与操作文档完整性")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    try:
        if args.self_test:
            return 0 if self_test() else 1
        entries = load_index(ROOT)
        if args.check:
            errors = check()
            if errors:
                print("\n".join(errors))
                return 1
            print("历史功能索引与现行操作入口检查通过；未核对归档原件或新规划内容。")
        print(report(entries, args.files or changed_files()))
        return 0
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
