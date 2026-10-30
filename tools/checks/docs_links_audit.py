"""检查 build/docs 的生成页面，不以源 Markdown 链接检查代替网页检查。

功能编号：无（开发文档构建门禁）。用仓库 marked 编译嵌入的 Markdown，
并执行生成 docs.js 中的纯链接改写，再检查正文和页面外壳的本地 href/src。
所有 HTML（包括复制的演示页、首页）都检查；不联网、不执行页面脚本，
不代替浏览器的 DOMPurify、布局、交互或页内锚点验收。

    python tools/checks/docs_links_audit.py
    python tools/checks/docs_links_audit.py --self-test
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
MARKED = ROOT / "src/static/marked.min.js"
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.I)

# Node 只做纯编译和字符串改写；不启动浏览器、不模拟 DOM、不执行正文脚本。
# 链接变换从生成物提取，不另抄一份 .md -> .html 规则导致两处变化不同步。
NODE = r"""
const fs = require('node:fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
let output;
if (input.mode === 'compile') {
  const marked = require(input.marked);
  output = input.values.map(raw => marked.parse(raw.replace(/^---\n[\s\S]*?\n---\n/, '')));
} else {
  const match = input.runtime.match(/box\.querySelectorAll\('a\[href\]'\)\.forEach\(a => \{([\s\S]*?)\n\s*\}\);/);
  if (!match) throw new Error('找不到 docs.js 的链接改写块，请同步检查器与生成器');
  const rewrite = new Function('a', match[1]);
  output = input.values.map(value => {
    const link = {
      getAttribute(name) { if (name !== 'href') throw new Error(name); return value; },
      setAttribute(name, next) { if (name !== 'href') throw new Error(name); value = next; }
    };
    rewrite(link);
    return value;
  });
}
process.stdout.write(JSON.stringify(output));
"""


@dataclass
class Link:
    page: Path
    tag: str
    attr: str
    value: str
    line: int
    origin: str


class PageParser(HTMLParser):
    """保留外壳资源；Markdown script 的内容另交 marked，不把代码块当标签。"""

    def __init__(self, page: Path, origin: str):
        super().__init__(convert_charrefs=True)
        self.page, self.origin = page, origin
        self.links: list[Link] = []
        self.markdown: list[str] = []
        self._payload: list[str] | None = None
        self.base_seen = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "base" and "href" in attrs:
            self.base_seen = True
        if tag == "script" and attrs.get("id") == "src" and attrs.get("type") == "text/markdown":
            self._payload = []
        for attr in ("href", "src", "poster", "xlink:href"):
            if attr in attrs and attrs[attr] is not None:
                self.links.append(Link(self.page, tag, attr, attrs[attr], self.getpos()[0], self.origin))
        if tag == "object" and attrs.get("data"):
            self.links.append(Link(self.page, tag, "data", attrs["data"], self.getpos()[0], self.origin))
        if tag == "meta" and attrs.get("http-equiv", "").lower() == "refresh":
            match = re.search(r"(?:^|;)\s*url\s*=\s*(.+)$", attrs.get("content", ""), re.I)
            if match:
                value = match[1].strip().strip("\"'")
                self.links.append(Link(self.page, tag, "refresh", value, self.getpos()[0], self.origin))

    def handle_endtag(self, tag):
        if tag == "script" and self._payload is not None:
            self.markdown.append("".join(self._payload))
            self._payload = None

    def handle_data(self, data):
        if self._payload is not None:
            self._payload.append(data)


def node_values(mode: str, values: list[str], runtime: str = "") -> list[str]:
    node = shutil.which("node")
    if not node:
        raise RuntimeError("需要 Node 执行项目自带 marked 的纯编译；未找到 node")
    result = subprocess.run(
        [node, "-e", NODE], input=json.dumps({"mode": mode, "marked": str(MARKED),
                                             "values": values, "runtime": runtime}),
        capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
    )
    if result.returncode:
        raise RuntimeError(f"marked/链接改写执行失败：{result.stderr.strip()}")
    output = json.loads(result.stdout)
    if not isinstance(output, list) or len(output) != len(values) or not all(isinstance(v, str) for v in output):
        raise RuntimeError("marked/链接改写输出结构不正确")
    return output


def local_target(link: Link, root: Path) -> tuple[Path | None, str | None]:
    value = link.value.strip()
    if not value or value.startswith(("#", "//")):
        return None, None
    if re.match(r"^[a-z]:[/\\]", value, re.I) or value.startswith("file:"):
        return None, "目录逃逸：不能依赖本机绝对文件路径"
    if SCHEME.match(value):
        return None, None
    try:
        path = urlsplit(value.replace("\\", "/")).path
        if not path:
            return None, None
        if re.search(r"%(?![0-9a-f]{2})", path, re.I):
            return None, "无效 URL：百分号编码不完整"
        path = unquote(path, encoding="utf-8", errors="strict").replace("\\", "/")
        if "\x00" in path:
            return None, "无效 URL：路径含 NUL"
        target = (root / path.lstrip("/") if path.startswith("/") else link.page.parent / path).resolve()
        if not target.is_relative_to(root):
            return target, "目录逃逸：目标不在生成文档目录内"
        if target.is_dir():
            target = (target / "index.html").resolve()
            if not target.is_relative_to(root):
                return target, "目录逃逸：目录首页指向文档目录外"
        return target, None if target.is_file() else "不存在文件"
    except (ValueError, OSError, UnicodeError) as exc:
        return None, f"无效 URL：{exc}"


def audit(root: Path) -> dict:
    root = root.resolve()
    if not root.is_dir():
        raise RuntimeError(f"没有生成目录：{root}；先运行 tools/build/build_docs.py")
    pages = sorted(root.rglob("*.html"))
    if not pages:
        raise RuntimeError(f"生成目录没有 HTML 页面：{root}")
    links, payloads, payload_pages, errors = [], [], [], []
    for page in pages:
        if not page.resolve().is_relative_to(root):
            errors.append({"page": str(page.relative_to(root)), "reason": "目录逃逸：HTML 指向目录外"})
            continue
        parser = PageParser(page, "外壳/HTML")
        parser.feed(page.read_text(encoding="utf-8"))
        parser.close()
        if parser.base_seen:
            errors.append({"page": str(page.relative_to(root)), "reason": "不支持 base href：会改变本地相对链接基准"})
        if len(parser.markdown) > 1:
            errors.append({"page": str(page.relative_to(root)), "reason": "页面含多个 Markdown 正文载荷"})
        links.extend(parser.links)
        payloads.extend(parser.markdown)
        payload_pages.extend([page] * len(parser.markdown))
    if payloads:
        bundled = root / "_site/marked.min.js"
        if not bundled.is_file() or bundled.read_bytes() != MARKED.read_bytes():
            raise RuntimeError("生成物 marked 缺失或与 src/static/marked.min.js 不同，请重新构建")
        runtime = (root / "_site/docs.js").read_text(encoding="utf-8")
        body_links = []
        for page, body in zip(payload_pages, node_values("compile", payloads)):
            parser = PageParser(page, "marked 正文")
            parser.feed(body)
            parser.close()
            if parser.base_seen:
                errors.append({"page": str(page.relative_to(root)), "reason": "正文不允许 base href"})
            body_links.extend(parser.links)
        anchors = [link for link in body_links if link.tag == "a" and link.attr == "href"]
        for link, rewritten in zip(anchors, node_values("rewrite", [a.value for a in anchors], runtime)):
            link.value = rewritten
        links.extend(body_links)
    # Prototype stylesheets carry their own font/image references. Validate those
    # against the generated site too; copying the CSS alone is not sufficient.
    for stylesheet in sorted(root.rglob("*.css")):
        if not stylesheet.resolve().is_relative_to(root):
            errors.append({"page": str(stylesheet.relative_to(root)), "reason": "目录逃逸：CSS 指向目录外"})
            continue
        css = re.sub(r"/\*.*?\*/", "", stylesheet.read_text(encoding="utf-8"), flags=re.S)
        for match in re.finditer(r"url\(\s*([^)]*?)\s*\)", css, re.I):
            value = match[1].strip().strip("\"'")
            links.append(Link(stylesheet, "css", "url", value, css.count("\n", 0, match.start()) + 1, "CSS 资源"))
    checked = skipped = 0
    for link in links:
        target, reason = local_target(link, root)
        if target is not None or reason:
            checked += 1
        else:
            skipped += 1
        if reason:
            item = asdict(link)
            item.update(page=link.page.relative_to(root).as_posix(), reason=reason)
            errors.append(item)
    return {"ok": not errors, "pages": len(pages), "markdown_pages": len(payloads),
            "local_references": checked, "external_or_anchor": skipped, "errors": errors}


def self_test() -> None:
    # 临时目录创建即受 context manager 管理；不改真实生成物，不要求先构建。
    module = ast.parse((ROOT / "tools/build/build_docs.py").read_text(encoding="utf-8"))
    runtime = next(ast.literal_eval(n.value) for n in module.body if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == "JS" for t in n.targets))
    with tempfile.TemporaryDirectory(prefix="ccwa-doc-links-") as temporary:
        root = Path(temporary) / "docs"
        (root / "_site").mkdir(parents=True)
        shutil.copy2(MARKED, root / "_site/marked.min.js")
        (root / "_site/docs.js").write_text(runtime, encoding="utf-8")
        (root / "中文 页.html").write_text("<p>目标</p>", encoding="utf-8")
        (root / "图.svg").write_text("<svg/>", encoding="utf-8")
        (root / "source.md").write_text("# 仅有源文档", encoding="utf-8")
        (Path(temporary) / "outside.html").write_text("外部哨兵", encoding="utf-8")
        cases = [
            ("编码中文、query、fragment", '[中文](%E4%B8%AD%E6%96%87%20%E9%A1%B5.html?x=1#标题) ![图](图.svg)', "", None),
            ("外部和锚点", '[站外](https://example.invalid/a.md) [协议相对](//example.invalid/a) [邮件](mailto:a@example.invalid) [页内](#标题)', "", None),
            ("Markdown 不存在文件", "[坏链接](missing.html)", "", "不存在文件"),
            ("Markdown 图片缺失", "![图](missing.svg)", "", "不存在文件"),
            ("外壳脚本缺失", "正文", '<script src="missing.js"></script>', "不存在文件"),
            ("相对目录逃逸", "[外部](../outside.html)", "", "目录逃逸"),
            ("编码目录逃逸", "[外部](%2e%2e/outside.html)", "", "目录逃逸"),
            ("改写后文件缺失", "[源文件存在](source.md#标题)", "", "不存在文件"),
            ("原始 HTML 链接也改写", '<a href="source.md">源文件</a>', "", "不存在文件"),
            ("meta refresh 缺失", "正文", '<meta http-equiv="refresh" content="0; url=missing.html">', "不存在文件"),
        ]
        for name, markdown, shell, expected in cases:
            (root / "index.html").write_text(
                f'<html>{shell}<script type="text/markdown" id="src">{markdown}</script></html>', encoding="utf-8")
            result = audit(root)
            if expected is None:
                assert result["ok"], (name, result)
            else:
                assert not result["ok"] and any(expected in e["reason"] for e in result["errors"]), (name, result)
            if name in ("改写后文件缺失", "原始 HTML 链接也改写"):
                assert any(e.get("value", "").startswith("source.html") for e in result["errors"]), result
            print(f"[PASS] {name}")
        (root / "index.html").write_text('<a href="中文 页.html">静态页</a>', encoding="utf-8")
        (root / "demo.html").write_text('<img src="missing.png">', encoding="utf-8")
        result = audit(root)
        assert not result["ok"] and any(e["page"] == "demo.html" for e in result["errors"]), result
        print("[PASS] 非 Markdown 演示页也检查")
        command = [sys.executable, str(Path(__file__).resolve()), "--root", str(root), "--json"]
        process = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert process.returncode == 1 and not json.loads(process.stdout)["ok"], process
        print("[PASS] CLI 断链返回非零退出码")
        (root / "demo.html").write_text('<img src="图.svg">', encoding="utf-8")
        process = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert process.returncode == 0 and json.loads(process.stdout)["ok"], process
        print("[PASS] CLI 正常页面返回零退出码")
    print("docs_links_audit self-test：13 项通过")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT / "build/docs")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        if args.self_test:
            self_test()
            return 0
        result = audit(args.root)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"生成网页链接检查失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"生成网页：{result['pages']} 页，Markdown 渲染 {result['markdown_pages']} 页，"
              f"本地引用 {result['local_references']} 处")
        for error in result["errors"]:
            print(f"[FAIL] {error['page']}:{error.get('line', '?')} "
                  f"{error.get('origin', '')} {error.get('value', '')} → {error['reason']}")
        print("通过（不代表浏览器交互已验收）" if result["ok"] else f"失败：{len(result['errors'])} 处")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
