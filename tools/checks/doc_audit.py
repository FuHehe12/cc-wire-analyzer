"""检查现行操作与使用说明、登记接口、链接路径，以及发布和打包约束。

默认仅检查程序仓库，不要求 planning 或私有治理文件。--self-test 验证
缺文档、错误命令、失效接口、断链等反例；语义与实机行为仍需人工验证。
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import shlex
import sys
from urllib.parse import parse_qsl, unquote, urlsplit

import doc_audit_support as support
from doc_audit_support import _git_ignored

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
REQUIRED_DOCS = (
    "docs/README.md", "docs/操作/开发与验证.md", "docs/操作/发布与恢复.md",
    "docs/操作/维护记录.md", "docs/使用/0.5快速上手.md", "docs/使用/0.5Agent使用.md",
)
CONTENT_MARKERS = {
    "docs/操作/开发与验证.md": ("verify_all.py", "隔离", "浏览器", "未"),
    "docs/操作/发布与恢复.md": ("build.spec", "RELEASE_NOTES.md", "校验", "恢复"),
    "docs/操作/维护记录.md": ("CHANGELOG", "git", "issue"),
    "docs/使用/0.5快速上手.md": ("录制", "src/main.py", "停止"),
    "docs/使用/0.5Agent使用.md": ("help --json", "next.page", "Idempotency-Key"),
}
PLANNED_PATHS: dict[str, set[str]] = {}
SOURCE_PATH = re.compile(r"\x60((?:src|tests|tools|docs)/[^\x60\n]+\.(?:py|md|html|mjs|js|cjs|css|json))\x60")
OLD_REF = re.compile(r"开发约定(?:\.md)?\x60?(?:\]\([^)\s]*\))?[ \t]*(?:「([^」\n]+)」|(?:的[ \t]*)?(第[一二三四五六七八九十]+节|§\s*\d|不变量\s*\d+))")
CURRENT_REF = re.compile(r"(开发与验证|发布与恢复|维护记录)(?:\.md)?「([^」\n]+)」")
MD_LINK = re.compile(r"!?\[[^\]\n]*\]\((<[^>\n]+>|[^)\s]+)(?:\s+[\"'][^)\n]*[\"'])?\)")


def document_errors(root: Path = ROOT) -> list[str]:
    errors = []
    for relative in REQUIRED_DOCS:
        path = root / relative
        if not path.is_file():
            errors.append(f"缺少现行文档：{relative}")
            continue
        text = path.read_text(encoding="utf-8")
        if not re.search(r"^#\s+\S", text, re.M):
            errors.append(f"{relative} 缺少文档标题")
        if relative != "docs/README.md":
            if len(re.findall(r"^##\s+\S", text, re.M)) < 2:
                errors.append(f"{relative} 缺少完整操作章节，不能只留跳转页")
            for marker in CONTENT_MARKERS[relative]:
                if marker not in text:
                    errors.append(f"{relative} 缺少必要操作内容：{marker}")
    actual = {p.relative_to(root).as_posix() for p in (root / "docs").rglob("*.md")}
    errors.extend(f"未登记的当前文档：{path}" for path in sorted(actual - set(REQUIRED_DOCS)))
    return errors


def _guide_all_text() -> str:
    return "\n".join((ROOT / path).read_text(encoding="utf-8") for path in REQUIRED_DOCS if "/操作/" in path)


def _guide_heading_names(text: str) -> set[str]:
    return {re.sub(r"[*\x60]", "", heading).strip() for heading in re.findall(r"^#{1,4}\s+(.+)$", text, re.M)}


def _check_guide_refs(texts: dict[str, str], names: set[str]) -> list[str]:
    errors = []
    for relative, text in texts.items():
        for line, body in enumerate(text.splitlines(), 1):
            if OLD_REF.search(body):
                errors.append(f"{relative}:{line} 指向已退出当前树的专题规则；请改为当前操作入口或历史记录")
            for match in CURRENT_REF.finditer(body):
                if match[2] not in names:
                    errors.append(f"{relative}:{line} 当前操作文档没有标题「{match[2]}」")
    return errors


def _planned_path_errors(texts: dict[str, str]) -> list[str]:
    return [f"{doc} → {path}：计划声明失效"
            for doc, paths in PLANNED_PATHS.items() for path in paths
            if f"\x60{path}\x60" not in texts.get(doc, "") or (ROOT / path).exists()]


def path_errors(texts: dict[str, str], root: Path) -> list[str]:
    missing = [(name, match[1]) for name, text in texts.items() for match in SOURCE_PATH.finditer(text)
               if not (root / match[1]).exists()]
    ignored = _git_ignored([path for _, path in missing]) if root == ROOT else set()
    return [f"{name} → {path}" for name, path in missing if path not in ignored
            and path not in PLANNED_PATHS.get(name, set())]


def link_errors(texts: dict[str, str], root: Path) -> list[str]:
    errors = []
    for name, text in texts.items():
        for match in MD_LINK.finditer(text):
            href = unquote(match[1].strip("<>"))
            parsed = urlsplit(href)
            if parsed.scheme or href.startswith("//"):
                continue
            target = ((root / name).parent / parsed.path if parsed.path else root / name).resolve()
            if not target.is_relative_to(root.resolve()):
                # These two optional workspace entry points have an explicit owner.
                # A missing sibling checkout must not break standalone program CI;
                # arbitrary escaping links are still errors, even if their file exists.
                entries = {(root.parent / "planning/docs" / entry).resolve()
                           for entry in ("README.md", "总览.md")}
                if target not in entries:
                    errors.append(f"{name} → {href}（越出程序仓库且不是约定的 planning 入口）")
                continue
            if not target.is_file():
                errors.append(f"{name} → {href}")
            elif parsed.fragment and target.suffix == ".md":
                headings = _guide_heading_names(target.read_text(encoding="utf-8"))
                anchors = {re.sub(r"[^\w\u4e00-\u9fff -]", "", h.lower()).replace(" ", "-") for h in headings}
                if parsed.fragment not in anchors:
                    errors.append(f"{name} → {href}（章节不存在）")
    return errors


def registry_facts():
    # This is the metadata-only path used by CLI help. No service is built.
    from ccwa.entry import _registry, _parser
    specs = _registry().specs()
    if not specs:
        raise ValueError("接口登记为空")
    facts = {spec.operation_id: spec for spec in specs}
    routes = {(spec.method, spec.path): spec for spec in specs}
    for path in (ROOT / "src/ccwa/app/http.py", ROOT / "src/ccwa/app/html_browser.py"):
        for match in re.finditer(r'add_(get|post)\("([^"]+)"', path.read_text(encoding="utf-8")):
            routes.setdefault((match[1].upper(), match[2]), None)
    return facts, routes, _parser()


def route_example(method, path, routes):
    """Return the spec and required path values for an exact or template route."""
    if (method, path) in routes:
        return routes[method, path], {name: "{" + name + "}" for name in re.findall(r"\{([a-z_]+)\}", path)}
    for (verb, template), spec in routes.items():
        if verb != method or "{" not in template:
            continue
        pattern = re.sub(r"\\\{([a-z_]+)\\\}", r"(?P<\1>[^/]+)", re.escape(template))
        if match := re.fullmatch(pattern, path):
            return spec, {key: unquote(value) for key, value in match.groupdict().items()}
    raise ValueError(f"未登记的接口 {method} {path}")


def validate_query_example(spec, pairs, paths=None):
    """Use the production registry's coercion and JSON Schema without executing it.

    Opaque path IDs may be documentation placeholders (STEP_ID or {id}), just as
    CLI routing treats them as strings. Their presence is mandatory. Parameter
    values retain their declared type/enum/range checks; no generic bypass exists.
    """
    from ccwa.query.registry import Registry
    if spec is None:
        if pairs:
            raise ValueError("此页面没有查询参数")
        return
    pairs, paths = list(pairs), dict(paths or {})
    required = set(re.findall(r"\{([a-z_]+)\}", spec.path))
    if set(paths) - required:
        raise ValueError("操作不接受这些路径参数：" + ", ".join(sorted(set(paths) - required)))
    for name in required:
        value = paths.get(name)
        if value is None:
            supplied = [item for key, item in pairs if key == name]
            if len(supplied) == 1:
                value = supplied[0]
                pairs = [(key, item) for key, item in pairs if key != name]
        if not value:
            raise ValueError(f"缺少路径参数 {name}")
    registry = Registry()
    registry.register(spec, lambda _: None)
    registry.validate_params(spec.operation_id, pairs)


def cli_query_values(parsed):
    pairs = []
    for item in parsed.param:
        key, separator, value = item.partition("=")
        if not separator:
            raise ValueError("--param 必须为 KEY=VALUE")
        pairs.append((key, value))
    for key, values in vars(parsed).items():
        if key.startswith("field_") and values is not None:
            pairs.extend((key[6:], value) for value in values)
    paths = {key[5:]: value for key, value in vars(parsed).items()
             if key.startswith("path_") and value is not None}
    return pairs, paths


def interface_errors(texts, facts, routes, parser) -> list[str]:
    from ccwa.core.errors import AppError
    errors = []
    for name, text in texts.items():
        for match in re.finditer(r"\b(GET|POST|PUT|DELETE|PATCH)\s+(/(?:api/|view\b)[^\s\x60\]\)>,，。]*)", text):
            method, value = match.groups()
            path, _, query = value.partition("?")
            try:
                spec, paths = route_example(method, path, routes)
                validate_query_example(spec, parse_qsl(query, keep_blank_values=True, strict_parsing=True), paths)
            except (ValueError, AppError) as exc:
                detail = exc.details if isinstance(exc, AppError) else str(exc)
                errors.append(f"{name}：接口示例与当前登记不一致 {method} {value}：{detail}")
        for line in text.splitlines():
            match = re.search(r"(?:uv run(?: --no-sync)? python|python)\s+src/main\.py(?:\s+([^\x60]*))?", line)
            if not match:
                continue
            command = (match[1] or "").strip()
            try:
                args = shlex.split(command, posix=True)
                if any(x in args for x in ("--help", "-h")):
                    continue
                from contextlib import redirect_stderr
                import io
                with redirect_stderr(io.StringIO()):
                    parsed = parser.parse_args(args)
                operation = getattr(parsed, "operation", None)
                topic = getattr(parsed, "topic", None)
                if operation:
                    spec = facts.get(operation)
                    wanted = "GET" if parsed.command == "query" else "POST"
                    if spec is None or spec.method != wanted or spec.audience != "shared":
                        errors.append(f"{name}：不可通过 {parsed.command} 调用 {operation}")
                    elif parsed.command == "query":
                        pairs, paths = cli_query_values(parsed)
                        validate_query_example(spec, pairs, paths)
                if topic and topic not in facts:
                    errors.append(f"{name}：帮助操作不存在 {topic}")
            except (ValueError, SystemExit, AppError):
                errors.append(f"{name}：命令格式与当前 CLI 不一致：{command}")
        for match in re.finditer(r"\x60((?:steps|sessions|tools|search|stats|compare|errors|unknowns|instructions|clients|jobs|runtime)\.[a-z_]+)\x60", text):
            if match[1] not in facts:
                errors.append(f"{name}：操作未登记 {match[1]}")
    return errors


def command_path_errors(texts: dict[str, str], root: Path) -> list[str]:
    errors = []
    for name, text in texts.items():
        for match in re.finditer(r"\bpython\s+((?:src|tests|tools)/[^\s\x60]+\.py)\b", text):
            if not (root / match[1]).is_file():
                errors.append(f"{name}：命令脚本不存在 {match[1]}")
        for match in re.finditer(r"\bpyinstaller\s+([^\s\x60]+\.spec)\b", text):
            if not (root / match[1]).is_file():
                errors.append(f"{name}：打包配置不存在 {match[1]}")
    return errors


def reference_texts() -> dict[str, str]:
    texts = {}
    for folder in ("src", "tests", "tools", ".github"):
        for path in (ROOT / folder).rglob("*"):
            if (path.is_file() and path.suffix in {".py", ".md", ".mjs", ".js", ".cjs", ".yml"}
                    and not {"vendor", "__pycache__", "legacy_resources"} & set(path.parts)
                    and path.name not in {"_version.py", "doc_audit.py", "doc_audit_selftest.py", "docs_workspace_selftest.py"}):
                texts[path.relative_to(ROOT).as_posix()] = path.read_text(encoding="utf-8")
    return texts


def spec_errors(specs: dict, root: Path) -> list[str]:
    errors = []
    if set(specs) != {"build.spec", "build-mac.spec"}:
        errors.append("必须核对 Windows 和 macOS 两份打包配置")
    for name, values in specs.items():
        if not values["datas"]:
            errors.append(f"{name} 的打包资源未能解析")
        errors.extend(f"{name} 打包资源不存在：{path}" for path in values["datas"] if not (root / path).exists())
        if not values["version_res"]:
            errors.append(f"{name} 缺少版本资源生成入口")
    if len(specs) == 2:
        first, second = specs.values()
        if first["datas"] != second["datas"] or first["hidden"] != second["hidden"]:
            errors.append("Windows 与 macOS 打包资源或显式依赖不一致")
    return errors


def audit() -> dict:
    errors = document_errors()
    paths = [ROOT / path for path in REQUIRED_DOCS] + [ROOT / "README.md", ROOT / "CONTRIBUTING.md"]
    texts = {path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8") for path in paths if path.is_file()}
    errors += path_errors(texts, ROOT) + link_errors(texts, ROOT) + command_path_errors(texts, ROOT)
    facts, routes, parser = registry_facts()
    errors += interface_errors(texts, facts, routes, parser)
    names = _guide_heading_names("\n".join(texts.values()))
    errors += _check_guide_refs(texts | reference_texts(), names) + _planned_path_errors(texts)
    errors += spec_errors(support._spec_facts(), ROOT)
    tokens = support._theme_tokens()
    errors += [f"主题缺少取值：{row}" for row in tokens["theme_gaps"]]
    errors += ["共用主题重复定义：" + value for value in tokens["shared_leaked"]]
    errors += ["主题引用未定义：" + value for value in tokens["unresolved_refs"]]
    errors += support._changelog_style() + support._changelog_layout() + support._blockquote_style()
    return {"ok": not errors, "errors": errors, "documents": len(texts), "operations": len(facts),
            "scope": "现行操作和使用说明、登记接口及发布约束；未读取 planning 或私有治理文件",
            "not_verified": ["真实界面交互", "平台实机", "产品方案正文"]}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        from doc_audit_selftest import run
        run()
        return 0
    try:
        result = audit()
    except (OSError, ValueError, KeyError) as exc:
        print(f"文档检查无法执行：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result["scope"])
        print(f"检查 {result['documents']} 份现行说明；接口依据为 {result['operations']} 项登记与 Schema。")
        print("\n".join("FAIL " + error for error in result["errors"]) if result["errors"] else "文档对账通过。")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
