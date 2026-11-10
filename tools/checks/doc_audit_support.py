"""Release, packaging and Git-path checks used by the current document audit."""
import ast
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
_SPECS = ("build.spec", "build-mac.spec")


def _read(path):
    return path.read_text(encoding="utf-8")


CHANGELOGS = (ROOT / "CHANGELOG.md", ROOT / "CHANGELOG-history.md")
_BLOCK_START = re.compile(r"^(?:#{1,6}\s|\||>|[-*+]\s|\d+[.)]\s|`{3,}|~{3,}|(?:---+|\*\*\*+|___+)\s*$)")


def _changelog_style(paths=None) -> list[str]:
    """检查两份必需的变更记录及全文机械硬折行，不限制正文长度。

    变更记录应解释问题、变化和影响，允许较长的完整段落。空行分段、表格、嵌套列表、
    围栏及缩进代码块、显式 Markdown 换行均保留。连续普通正文行视为机械续行。
    """
    wrapped = []
    for path in (CHANGELOGS if paths is None else paths):
        if not path.is_file():
            raise SystemExit(f"[doc_audit] 必需变更记录不存在：{path}")
        text = path.read_text(encoding="utf-8")
        fence = None
        prev_blank, prev_quote, prev_structural = True, False, False
        prev_explicit_break, indented_code = False, False
        for i, ln in enumerate(text.splitlines(), 1):
            stripped = ln.strip()
            marker = re.match(r"^(`{3,}|~{3,})", stripped)
            if fence:
                if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and stripped == marker[1]:
                    fence = None
                    prev_structural = True
                continue
            if marker:
                fence = marker[1]
                prev_blank, prev_quote, prev_structural = False, False, True
                continue
            if not stripped:
                prev_blank, prev_quote = True, False
                continue
            if (ln.startswith("    ") or ln.startswith("\t")) and (prev_blank or indented_code) and not _BLOCK_START.match(stripped):
                indented_code = True
                prev_blank, prev_structural = False, True
                continue
            indented_code = False
            is_quote = stripped.startswith(">")
            structural = bool(re.match(r"^(?:#{1,6}\s|\||(?:---+|\*\*\*+|___+)\s*$)", stripped))
            if not prev_blank and not prev_structural and not prev_explicit_break and not _BLOCK_START.match(stripped):
                wrapped.append(f"{path.name}:{i} 续行(上一行被硬折了):{stripped[:40]}…")
            elif is_quote and prev_quote and stripped != ">" and not prev_explicit_break:
                wrapped.append(f"{path.name}:{i} 引用块被折成多行:{stripped[:40]}…")
            prev_blank = stripped == ">"
            prev_quote = is_quote and not prev_blank
            prev_structural = structural
            prev_explicit_break = ln.endswith("  ") or ln.endswith("\\")
    return wrapped


RELEASE_NOTES = ROOT / "RELEASE_NOTES.md"
_VER_HEAD = re.compile(r"^## (v\d+\.\d+\.\d+\S*)")
_LANG_HEAD = re.compile(r"^#{3,4}\s*(中文|English|日本語)\s*$")
_RN_LANGS = ("## 中文", "## English", "## 日本語")


def _changelog_layout(cur=None, hist=None, notes=None) -> list[str]:
    """检查三份变更记录的分层。

    `CHANGELOG.md` 只保留最新一版；两份 CHANGELOG 只用中文，不出现 `### English`
    这类语言小节；三语正文独立在 `RELEASE_NOTES.md`，其自报 tag 必须等于
    CHANGELOG 当前版本，否则发版会带上错误版本的说明。
    """
    cur = CHANGELOGS[0] if cur is None else cur
    hist = CHANGELOGS[1] if hist is None else hist
    notes = RELEASE_NOTES if notes is None else notes
    bad: list[str] = []

    cur_text = cur.read_text(encoding="utf-8") if cur.is_file() else ""
    versions = [m[1] for ln in cur_text.splitlines() if (m := _VER_HEAD.match(ln))]
    if len(versions) > 1:
        bad.append(f"{cur.name} 留了 {len(versions)} 个版本（{'、'.join(versions)}），只准留最新一个，其余搬进 {hist.name}")

    for path in (cur, hist):
        if not path.is_file():
            continue
        for i, ln in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if m := _LANG_HEAD.match(ln.strip()):
                bad.append(f"{path.name}:{i} 出现语言小节「{m[1]}」——根目录变更记录只用中文，三语在 {notes.name}")

    if not notes.is_file():
        bad.append(f"{notes.name} 不存在——GitHub 发布的三语正文取自它")
        return bad
    nt = notes.read_text(encoding="utf-8")
    missing = [h for h in _RN_LANGS if h not in nt.splitlines()]
    if missing:
        bad.append(f"{notes.name} 缺语言小节：{'、'.join(missing)}")
    m = re.search(r"^tag:[ \t]*(\S+)", nt, re.M)
    if not m:
        bad.append(f"{notes.name} 首部注释里没有 `tag: vX.Y.Z`，CI 靠它挡「忘了更新」")
    elif versions and m[1] != versions[0]:
        bad.append(f"{notes.name} 自报 {m[1]}，{cur.name} 当前是 {versions[0]}——发版前必须一致")
    return bad


# `>` 块只允许三类：emoji 警示、`**自检**` 同步钩子、每篇第一个块。
# 引用块用于扫读时必须跳出来的内容，不用于修辞强调。
_BQ_EMOJI = re.compile(r"^[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF]")


def _blockquote_style(paths=None) -> list[str]:
    """docs/ 里的 `>` 块必须属三类之一：emoji 警示 / `**自检**` 同步钩子 / 每篇第一个块。

    第三类是文档开头的「读者 + 触发时机」声明，每篇只有一个，因此判据就是
    "文件里第一个块"——不用认措辞，措辞会变，位置不会。

    **只查 docs/**：`research/` 装路线、判据、踩坑记录，是过程记录不是参考手册，
    允许自由文体；`docs/guides/` 的读者在本项目之外，同理不套。
    """
    out = []
    # guides/ 的读者在本项目之外，不套用本项目的引用块文体。
    for p in (paths if paths is not None else sorted(
            p for p in DOCS.rglob("*.md") if DOCS / "guides" not in p.parents)):
        lines = _read(p).split("\n")
        i, first = 0, True
        while i < len(lines):
            if not lines[i].startswith(">"):
                i += 1
                continue
            j = i
            while j < len(lines) and lines[j].startswith(">"):
                j += 1
            body = " ".join(re.sub(r"^>\s?", "", x) for x in lines[i:j]).strip()
            if not (first or _BQ_EMOJI.match(body) or body.startswith("**自检**")):
                out.append(f"{p.name}:{i + 1} 修辞性引用块（降级为正文）：{body[:36]}…")
            first = False
            i = j
    return out


def _spec_facts() -> dict:
    """两份 PyInstaller spec 的 `datas` 源路径、显式 `hiddenimports` 与版本资源入口。

    1. **datas 源路径必须存在**：漏掉时打包会失败，或产物缺少说明书，而 `/api/ai-guide`
       找不到文件时会静默回落到最小速查。
    2. **两份 spec 不许分叉**：平台后端可以不同，但显式写死的 datas 和 hiddenimports
       必须一致，否则某个平台会缺依赖或资源。
    3. **两份 spec 都必须刻版本资源**：缺少 `version_res` 时，该平台产物在程序外看不到版本。
    """
    out = {}
    for name in _SPECS:
        t = _read(ROOT / name)
        m = re.search(r"datas\s*=\s*\[(.*?)\n\]", t, re.S)
        datas = re.findall(r"\(\s*'([^']+)'\s*,", m.group(1)) if m else []
        h = re.search(r"hiddenimports\s*=[^\n]*?\+\s*\[([^\]]*)\]", t)
        hidden = re.findall(r"'([A-Za-z_][A-Za-z_0-9]*)'", h.group(1)) if h else []
        if "from package_inputs import payload" in t and "datas, hiddenimports = payload(SPECPATH)" in t:
            # The 0.5 specs share a declarative payload. Read its constants by
            # AST, without executing PyInstaller hooks during document checks.
            payload = ast.parse(_read(ROOT / "tools/build/package_inputs.py"))
            constants = {node.targets[0].id: ast.literal_eval(node.value) for node in payload.body
                         if isinstance(node, ast.Assign) and len(node.targets) == 1
                         and isinstance(node.targets[0], ast.Name)
                         and node.targets[0].id in {"DATA_FILES", "HIDDEN_IMPORTS"}}
            datas = [source for source, _ in constants["DATA_FILES"]]
            hidden = constants["HIDDEN_IMPORTS"]
        # 版本资源由 `tools/build/version_res.py` 提供；这里只核对 spec 是否引用它，
        # 不核对具体调用（Windows 用 VERSIONINFO，macOS 用 Info.plist）。
        out[name] = {"datas": sorted(datas), "hidden": sorted(hidden),
                     "version_res": "from version_res import" in t}
    return out


def _git_ignored(paths: list[str]) -> set[str]:
    """这些路径里哪些被 `.gitignore` 排除；生成物在文档中被提到不算断链。

    例如 `src/_version.py` 由构建从 git tag 生成，干净 checkout 里不存在。用
    `git check-ignore` 而不是硬编码豁免名单，新增生成物无需维护名单。没有 git 时
    退回严格判断：宁可多报，不可漏报。
    """
    if not paths:
        return set()
    try:
        # Windows 的 text=True 会把输入换行写成 CRLF，Git 会把前一行的 CR 当作
        # 文件名一部分，导致批量查询只认最后一项。NUL 分隔的 UTF-8 字节同时避免此问题和路径转义。
        r = subprocess.run(["git", "-c", "core.quotepath=false", "check-ignore", "--stdin", "-z"],
                           input=b"\0".join(p.encode("utf-8") for p in paths) + b"\0",
                           capture_output=True, cwd=ROOT, timeout=15)
        if r.returncode not in (0, 1):
            return set()
        return {p.replace("\\", "/") for p in r.stdout.decode("utf-8").split("\0") if p}
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return set()
