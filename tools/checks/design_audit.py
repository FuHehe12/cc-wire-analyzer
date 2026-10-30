"""Check the planned 0.5 specification independently from the running 0.4 code.

Usage: python tools/checks/design_audit.py --planning-root <planning> | --self-test
Checks coverage and registry structure, not whether the product is implemented.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import argparse
import re
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
FEATURE = re.compile(r"^##\s+((?:REC|PRO|SEQ|TOOL|CON|APP|NFR)-\d+)\b", re.M)
MATRIX = re.compile(r"^\| ((?:REC|PRO|SEQ|TOOL|CON|APP|NFR)-\d+) \|", re.M)
OP = re.compile(r"^\| ([a-z][a-z0-9_.]+) \| `([^`]+)` \|", re.M)
DESIGNS = ("架构总览", "旧代码分析", "公共接口", "工程与实施", "接入", "录制与存储",
           "协议解析", "Agent时序", "查询与处理工具", "界面规格", "前端实现", "Agent接口梳理")
NEW_FIGURES = ("运行与模块", "模块依赖", "请求提交时序", "旧代码映射",
               "前端-工作台", "前端-阅读路径", "后端-缓存发布", "后端-请求录制时序")


def coverage_errors(ledger: str, matrix: str) -> list[str]:
    expected = set(FEATURE.findall(ledger))
    rows = MATRIX.findall(matrix)
    actual = set(rows)
    errors = [f"功能没有开发定位：{x}" for x in sorted(expected - actual)]
    errors += [f"开发矩阵使用不存在的功能：{x}" for x in sorted(actual - expected)]
    errors += [f"功能重复登记：{x}" for x, n in Counter(rows).items() if n > 1]
    if not expected:
        errors.append("功能台账为空或标题格式已变化")
    return errors


def registry_errors(text: str) -> list[str]:
    errors: list[str] = []
    read = text.partition("### 读取接口")[2].partition("### 操作接口")[0]
    write = text.partition("### 操作接口")[2].partition("## 六、")[0]
    entries = [(op, "GET", path) for op, path in OP.findall(read)]
    entries += [(op, "POST", path) for op, path in OP.findall(write)]
    if not read or not write or not entries:
        return ["公共接口缺读取/操作登记表，或表格格式已变化"]
    errors += [f"operation_id 重复：{k}" for k, n in Counter(x[0] for x in entries).items() if n > 1]
    errors += [f"HTTP 方法和路径重复：{k}" for k, n in Counter(x[1:] for x in entries).items() if n > 1]
    for op, method, path in entries:
        if not path.startswith("/api/") or "?" in path or ".." in path:
            errors.append(f"登记路径不是合法管理路径：{op} {path}")
        if op.startswith("ui.") and not path.startswith("/api/ui/"):
            errors.append(f"UI 操作未进入 UI 命名空间：{op}")
        if method == "GET" and op.endswith((".delete", ".save", ".apply", ".restore")):
            errors.append(f"有副作用的操作登记为 GET：{op}")
    return errors


def svg_errors(text: str) -> list[str]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [f"SVG XML 无法解析：{exc}"]
    errors: list[str] = []
    tag = lambda element: element.tag.rsplit("}", 1)[-1]
    if tag(root) != "svg" or root.get("width") != "720":
        errors.append("SVG 必须为 720 宽")
    names = {tag(x) for x in root.iter()}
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
    docs = planning_root.resolve() / "docs"
    if not (docs / "需求").is_dir():
        raise ValueError(f"指定 planning 缺少需求目录：{docs}")
    ledger = "\n".join(p.read_text(encoding="utf-8") for p in (docs / "需求").glob("*.md"))
    matrix = (docs / "设计/工程与实施.md").read_text(encoding="utf-8")
    public = (docs / "设计/公共接口.md").read_text(encoding="utf-8")
    errors = coverage_errors(ledger, matrix) + registry_errors(public)
    for name in DESIGNS:
        path = docs / "设计" / f"{name}.md"
        if not path.is_file() or len(path.read_text(encoding="utf-8")) < 1000:
            errors.append(f"设计缺少正文：{name}")
    for name in NEW_FIGURES:
        path = docs / "assets" / f"{name}.svg"
        if not path.is_file():
            errors.append(f"配图不存在：{name}")
        else:
            errors.extend(f"{name}: {e}" for e in svg_errors(path.read_text(encoding="utf-8")))
    return errors, {"features": len(set(FEATURE.findall(ledger))), "designs": len(DESIGNS),
                    "operations": len(OP.findall(public)), "figures": len(NEW_FIGURES)}


def self_test() -> None:
    ledger = "## REC-01 录制\n## APP-01 更新\n"
    matrix = "| REC-01 | store |\n| APP-01 | app |\n"
    valid = ("### 读取接口\n| steps.list | `/api/steps` | rows |\n"
             "### 操作接口\n| ui.config.save | `/api/ui/config` | form |\n## 六、权限\n")
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="720"><title>x</title><desc>x</desc></svg>'
    cases = [
        ("完整功能覆盖", not coverage_errors(ledger, matrix)),
        ("遗漏功能会失败", bool(coverage_errors(ledger, "| REC-01 | store |\n"))),
        ("新增未知编号会失败", bool(coverage_errors(ledger, matrix + "| REC-99 | x |\n"))),
        ("重复功能会失败", bool(coverage_errors(ledger, matrix + "| REC-01 | x |\n"))),
        ("完整登记", not registry_errors(valid)),
        ("重复登记会失败", bool(registry_errors(valid.replace("### 操作接口", "| steps.list | `/api/steps` | rows |\n### 操作接口")))),
        ("GET 副作用会失败", bool(registry_errors(valid.replace("steps.list", "steps.delete")))),
        ("UI 权限路径会失败", bool(registry_errors(valid.replace("/api/ui/config", "/api/config")))),
        ("空登记会失败", bool(registry_errors(""))),
        ("正常 SVG", not svg_errors(svg)),
        ("脚本配图会失败", bool(svg_errors(svg.replace("</svg>", "<script>x</script></svg>")))),
        ("外部资源会失败", bool(svg_errors(svg.replace("</svg>", '<image href="https://example.test/a"/></svg>')))),
        ("损坏 XML 会失败", bool(svg_errors("<svg>"))),
        ("缺可访问名称会失败", bool(svg_errors('<svg width="720"/>'))),
    ]
    for name, passed in cases:
        print(f"{'PASS' if passed else 'FAIL'} {name}")
    if not all(p for _, p in cases):
        raise SystemExit(1)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--planning-root", type=Path, help="明确指定完整规划对象，不自动猜测相邻目录")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not args.planning_root:
        parser.error("检查设计必须明确指定 --planning-root；程序 CI 不隐式检查工作区规划")
    try:
        errors, counts = audit(args.planning_root)
    except (OSError, ValueError) as exc:
        print(f"工作区规划检查无法执行：{exc}", file=sys.stderr)
        return 1
    print("工作区规划结构检查：" + "、".join(f"{k}={v}" for k, v in counts.items()))
    if errors:
        print("\n".join(f"FAIL {x}" for x in errors))
        return 1
    print("通过；这不代表设计语义正确或产品已实现，仍须评审与运行验收。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
