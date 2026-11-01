"""Retained release, packaging, theme and Git-path checks used by the current document audit."""
import ast
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC, DOCS = ROOT / "src", ROOT / "docs"
_SPECS = ("build.spec", "build-mac.spec")


def _read(path):
    return path.read_text(encoding="utf-8")


def _theme_tokens() -> dict:
    """index.html 的语义 token 覆盖面。

    三块的定位：`主题无关` = 三套共用（字体/圆角/过渡），`深色取值` = 默认外观的颜色与阴影，
    两个 `html[data-theme=...]` = 另外两套的取值。判据两条，都是机械的：
      · 深色块里的每个 token，classic 与 light 都必须给出取值——漏一个，那套外观会静默
        落回深色的颜色（不报错、不白屏，只是某个组件在浅底上变成深色块）；
      · 定义了却没人 `var()` 引用的 token 是死的——留着只会让下一个人从里面挑错。
      · **引用了却没人定义、且没写 fallback 的 token 是隐形失效**（260826 加）：CSS 里
        `color:var(--没定义)` 不是报错也不是落回默认值，而是整条声明作废，颜色静默继承父级。
        分析视图（260808 加入）沿用一套老命名（`--text` / `--text-dim` / `--bg`），21 处引用
        就这么空转了两周多没人发现——那一族颜色分层在三套外观下全部消失，而界面看起来"有颜色"。
        带 fallback 的引用（`var(--mono,ui-monospace)`）不算这一类：它有确定的降级结果，
        只是可能降到不想要的值上，那是判断题不是错误。
    主题块**覆盖**共用 token 是合法的（实验室日光覆盖了画布网格），不算差异。
    """
    text = _read(SRC / "templates" / "index.html")

    def block(pat: str) -> set[str]:
        m = re.search(pat, text, re.S)
        return set(re.findall(r"(--[a-z0-9-]+)\s*:", m.group(1))) if m else set()

    shared = block(r"主题无关 token.*?\n:root\{(.*?)\n\}")
    dark = block(r"\n:root\{\n\s*/\* ===== 深色专业模式(.*?)\n\}")
    themes = {name: block(r'html\[data-theme="' + name + r'"\]\{(.*?)\n\}')
              for name in ("classic", "light")}
    used = set(re.findall(r"var\((--[a-z0-9-]+)", text))
    # 主题选择器上的局部变量（.theme-option 的色板样例）不是全局 token，不参与
    local = set(re.findall(r"--swatch-[a-z]+", text))
    # 无 fallback 的引用（`var(--x)` 而非 `var(--x, 兜底)`）对着**文件里任何地方**的定义解析：
    # 组件局部变量（`.sticky:nth-of-type(3n){--paper:…}`）与 JS 内联下发的（`--tilt`）都算数。
    bare = set(re.findall(r"var\(\s*(--[a-z0-9-]+)\s*\)", text))
    anywhere = set(re.findall(r"(--[a-z0-9-]+)\s*:", text))

    return {
        "counts": {"shared": len(shared), "dark": len(dark),
                   **{k: len(v) for k, v in themes.items()}},
        "theme_gaps": [{"theme": k, "missing": sorted(dark - v)}
                       for k, v in themes.items() if dark - v],
        "shared_leaked": sorted((shared & dark)),   # 拆块拆漏了：同一个 token 两边都定义
        "dead_tokens": sorted((shared | dark) - used - local),
        "unresolved_refs": sorted(bare - anywhere),
    }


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
    """三份变更记录的分层（260913 定，口径见 CLAUDE.md「CHANGELOG 纪律」）。

    查三件靠人记就一定会漂的事：`CHANGELOG.md` 只准留最新一版（多留一版它就开始变流水账）；
    两份 CHANGELOG 只用中文，不准再出现 `### English` 这类语言小节；三语正文独立在
    `RELEASE_NOTES.md`，且它自报的 tag 必须等于 CHANGELOG 里那一版——发版时漏改它，
    CI 会拿上一版的说明去发 Release，这条把那次失败提前到本地。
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


# `>` 块允许的三类。参考手册里的引用块要承担**功能**（扫读时必须跳出来的东西），
# 不承担**修辞**——一份文档里抬起来 20 次，等于一次也没抬。260904 立，来由见
# workspace-spec `issues/closed/260904_撤销文档写作工作流.md`：工作区曾有一条
# 「强引言用块引用突出」的写作工作流，本项目 docs/ 照着长到 118 块，那条已撤。
_BQ_EMOJI = re.compile(r"^[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF]")


def _blockquote_style(paths=None) -> list[str]:
    """docs/ 里的 `>` 块必须属三类之一：emoji 警示 / `**自检**` 同步钩子 / 每篇第一个块。

    第三类是文档开头的「读者 + 触发时机」声明（批三受众收敛立的），每篇只有一个，
    因此判据就是"文件里第一个块"——不用去认它的措辞，措辞会变，位置不会。

    **只查 docs/**：`research/` 装路线、判据、踩坑记录，是过程记录不是参考手册，
    允许自由文体；`docs/guides/` 的读者在本项目之外，同理不套。
    """
    out = []
    # guides/ 继承原 handbook/ 的文体边界，仅当前项目规范执行引用块样式规则。
    # guides 仍在 DOC_FILES 中，端点、枚举、路径和链接检查不变。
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
    """两份 PyInstaller spec 的 `datas` 源路径与显式 `hiddenimports`。

    两条检查，各防一个已经发生过的事故：

    1. **datas 源路径必须存在**。260808 把 `docs/AI_USAGE.md` 移进 `reference/` 时，两份 spec
       里的源路径是**靠人工 grep 发现的**——漏了的话打包会失败，或者更糟：产物少一份说明书，
       而 `/api/ai-guide` 找不到文件时是**静默回落**到最小速查的，没人会注意到。
    2. **两份 spec 不许分叉**。注释自己记着「260801 发现两个 spec 分叉」：mac spec 没跟上
       `brotli`，于是 macOS 产物对非流式响应（安全分类器正是非流式）的 body/usage 整段丢失。
       平台后端不同是合理的（EdgeChromium vs WebKit），所以只对账**显式写死的那部分**。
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
        # 3. **两份 spec 都必须刻版本资源**（260808）。产物在程序外能不能看出版本，
        #    全靠 `tools/build/version_res.py`；哪份 spec 掉了这行，那个平台的产物就退回
        #    "属性页一片空白"。两个平台各取一半（Windows 的 VERSIONINFO / macOS 的
        #    Info.plist），所以只对账"有没有用这个模块"，不对账具体调用了哪个函数。
        out[name] = {"datas": sorted(datas), "hidden": sorted(hidden),
                     "version_res": "from version_res import" in t}
    return out


def _git_ignored(paths: list[str]) -> set[str]:
    """这些路径里哪些被 `.gitignore` 排除——**生成物，文档提到它们不算断链**。

    来由是 `src/_version.py`（260808 CI 首跑抓到）：CI 构建前从 git tag 生成它，仓库里没有。
    本地跑对账时它存在（本地构建生成过），**干净 checkout 里不存在**——所以这条差异
    在本地永远看不见，只在 CI 里现身。这正是加 CI 验证的价值，也说明"本地全绿"从来
    不等于"没问题"。

    用 `git check-ignore` 而不是硬编码一张豁免名单：名单是要人维护的，下一个生成物
    出现时没人记得加——而那正是这个项目反复记录的腐化形态。
    没有 git 时退回严格判断（宁可多报，不可漏报）。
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
