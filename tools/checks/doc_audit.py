"""文档对账闸门：把**代码里的事实**与**文档里的说法**摆在一起，不改任何东西，但会挡发版。

    uv run python tools/checks/doc_audit.py            # 人看；有硬差异则退出码 1
    uv run python tools/checks/doc_audit.py --json     # 给 agent；数据里看 `ok` 字段
    uv run python tools/checks/doc_audit.py --self-test

**退出码语义（260808 从"永远 0"改成"硬差异即 1"）**：差异分两类，判据见 `_rows()`——
文档**说错**（幽灵端点 / 断链 / 过期的 `IDX_SCHEMA` / 不存在的自测文件 / 缺取值的 token）
会挡；文档**没说**（内部端点、未登记的子命令、死 token）只提示。不分类就一律挡的话，
第一个有意不公开的内部端点就会卡住发版，接着有人会加 `|| true`，闸门永久失效。

这一步是它从"报告"变成"门"的关键：一个永远 exit 0 的检查靠人记得跑、记得看，而
`docs/开发/开发约定.md`「机器门禁与人工核对」自己的判据就是**需要人工定期同步的药方自己就是下一处腐化**。
`.github/workflows/release.yml` 在 PyInstaller 之前跑它，fail-fast。

为什么存在（旧文档策略里挂了很久的"待实现"，现行规则见 `docs/开发/开发约定.md`「机器门禁与人工核对」）：
那份策略自己给出的判据是——**给腐化开的药方如果需要人工定期同步，它自己就是下一处腐化**。
文档矩阵已有 8 份、24 万字符，靠"改功能时记得回读"守不住：已经发生过的实例包括
CONTRIBUTING 复述的开发约定失真（自测停在 2 条、不变量停在 3 条、"dev server 实时读模板"
是错的，还真的骗到了人）、验证清单指向不存在的 `settings_guard_selftest.py`、
`IDX_SCHEMA` 在文档里标 4 而代码是 5。这些**全都是机器可判定的**。

对账清单（都只查"机器能判定"的，语义正确性交给人；**不写条数**——条数会长，写了就是下一处腐化）：
  1. HTTP 端点：`@app.route` 的全集 vs 各文档端点表提到的
  2. CLI 子命令：`sub.add_parser` 的全集 vs 文档提到的
  3. 文档里写到的仓库文件路径是否真实存在（防"指了个空"）
     精确声明的计划入口只免指定文档的文字引用，真实链接仍核对；计划声明失效也报错
  4. 文档里引用的 `IDX_SCHEMA = N` 是否与代码一致
  5. 开发约定「验证」节列的自测命令，对应文件是否存在
  6. 界面语义 token：深色块里的每个 token，`classic`/`light` 是否都给了取值；有没有无人引用的死 token
  7. 端点标题的机械事实（260904）：同一 (方法, 路径) 只准占一节；标题声明的方法与查询参数
     必须在代码里成立；`error_code` 的取值必须在代码里出现过
  8. markdown 相对链接点得到（第 3 项查的是"反引号里提到的文件在不在"，这项查"点下去到不到"）
  9. 当前与历史 CHANGELOG 必须存在，全文不许机械硬折行；长度不机械检查（口径「一条一句」见 CLAUDE.md）。
     另查三份变更记录的分层（260913）：`CHANGELOG.md` 只准留一个版本、两份 CHANGELOG 不准出现语言小节、
     `RELEASE_NOTES.md` 三语齐全且自报 tag 与 CHANGELOG 里那一版一致
  10. 仍采用旧 §3.1 端点分组表时检查**组覆盖**（软，260912）：每个 `/api/<组>` 前缀在表里出现过。
      规划中的功能覆盖与登记结构须显式运行 design_audit；本脚本不声称已检查规划
  11. 引用开发约定的写法（硬，260925）：代码注释、文档、本地 CLAUDE.md 里「开发约定」后面跟的
      「小节标题」必须是开发约定里真实存在的标题；按节号引用（第 X 节 / § / 不变量 N）一律报错。
      节号会随章节调整变，引用它的地方不会跟着变：260925 实查 43 处数字引用约 17 处已经指错

最后一项是 v0.4.7 加的，来由与前面几项一样：三主题落地后，"新加的 token 要三套都定义"
这条只存在于人的记忆里——实测当时就有 7 个 token 定义了从没被引用。为了让它可判定，
`:root` 拆成了「主题无关」与「深色取值」两块（见 index.html 顶部注释）：**共用的不该出现在
主题块里，深色块里的必须在两个主题块里都有**——这两句都是纯机械判断。

对**软**差异仍与 `lane_probe` / `self-audit 工作流` 同哲学：摊开证据、不替人做判断——
文档有意不提某个内部端点是合理的，那类输出是清单不是断言。硬差异不适用这条：
文档说了代码里不成立的事，没有"留给人判断"的余地。
"""
from __future__ import annotations

import ast
import json
import pathlib
import re
import subprocess
import sys

# Windows 默认控制台是 GBK，编不出 ✓ 之类的字符 → print 抛 UnicodeEncodeError，脚本以非零码
# 退出，**检查全过也会被读成失败**（260808 撞到：check_render 全 OK 却崩在最后那句 ALL PASSED）。
# src/ 的自测脚本一直有这段，tools/ 四个漏了；中文输出在 GBK 下也只是乱码不可读。
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC, DOCS = ROOT / "src", ROOT / "docs"
# 当前规范按职责分类；issues/ 是过程资料，不作为当前规范。
DESIGN = DOCS / "设计"
DEVELOPMENT = DOCS / "开发"
USAGE = DOCS / "使用"
GUIDE = DEVELOPMENT / "开发约定.md"
# 260927 开发约定拆成一个目录：入口 GUIDE 加十来篇专题。「开发约定「X」」在整个目录的标题里找；
# 讲引用写法的那一篇正文里有故意写错的示例（「第五节」「§2.5」），不扫它。
GUIDE_REF_EXAMPLES = DEVELOPMENT / "改动流程与文档.md"


def _guide_all_text() -> str:
    """开发约定目录全部正文。入口必须在（缺了报错），其余按目录现有的读。"""
    return "\n".join([_read_required(GUIDE)] + [_read(p) for p in sorted(DEVELOPMENT.glob("*.md")) if p != GUIDE])


REQUIRED_DOCS = [GUIDE] + [USAGE / name for name in ("AI_USAGE.md", "API契约.md", "界面导览.md")]

# 具名参考文档的正文下限（字符）。**防的是「文件在、正文没了」**：260906 一次文档合并把
# 开发约定与 API 契约掏成 3 行「正文已并入说明书」的兼容跳转页，文件仍然存在，于是
# `_read_required` 的「不存在就报错」拦不住，所有正则匹配不到任何东西，每条检查静默变成
# 「永远通过」——正是本文件反复防的惯犯 ③（静默吞异常），只是换了个入口。
# 阈值取 2000：最短的具名文档也在万字量级，跳转页在百字量级，中间隔着一个数量级。
MIN_REQUIRED_CHARS = 2000

# 文档面：当前工作文档中所有端点/命令/路径声明（本地 CLAUDE.md 与 issues/ 不进对账——
# 它们是过程记录，允许留下当时的说法）。
DOC_FILES = (sorted(DEVELOPMENT.glob("*.md")) + sorted(USAGE.glob("*.md"))
             + [DOCS / "README.md", ROOT / "README.md", ROOT / "CONTRIBUTING.md"])
# 端点表也在代码里躺着一份（产物自带的说明书回落），一并当"文档面"对账。
GUIDE_FALLBACK = SRC / "app.py"
# 0.5 开发规格描述将来的接口与枚举，使用文档仍描述当前程序。分别核对，不能
# 把新错误码误认成旧 doctor_code。这里只分开实现值对账；断链、路径、章节仍全查。
# 开发规格自己的接口唯一性、功能覆盖与配图由 design_audit 检查；实现后逐篇撤下名单。
DRAFT_05 = {"docs/设计/Agent接口梳理.md", "docs/设计/公共接口.md", "docs/设计/工程与实施.md",
            "docs/设计/架构总览.md", "docs/设计/前端实现.md", "docs/设计/界面规格.md",
            "docs/设计/接入.md", "docs/设计/录制与存储.md", "docs/设计/协议解析.md",
            "docs/设计/Agent时序.md", "docs/设计/查询与处理工具.md"}

# 迁移期间明确规划、尚未创建的新入口。只免指定文档中的反引号路径声明，
# 不免 Markdown 链接，也不免该文档里的其他缺失文件；A0 创建文件后撤下相应声明。
PLANNED_PATHS: dict[str, set[str]] = {}  # 260928：view.html 改由 query/html_*.py 生成，声明撤下

# 文档仍引用的外部工具端点才可逐条豁免，并注明所属工具；不能整篇免查。
# 260927：旧 zcode 端点已无引用，删除其豁免。目前没有现行例外。
EXTERNAL_ENDPOINTS: set[str] = set()


def _read(p: pathlib.Path) -> str:
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


def _read_required(p: pathlib.Path) -> str:
    """读一份**具名依赖**的文档——缺了就报错，不容忍。

    与 `_read` 的区别正是本函数存在的理由：`_read` 读不到就返回 `""`，这对**批量扫描**是对的
    （少一份文档不该让整个对账崩）；但对**具名依赖**是灾难——文档被移走后正则匹配不到任何
    东西，那条检查就静默变成「永远通过」，而脚本照样打印「对账干净」。**「文件不见了」与
    「文件里没问题」在返回值上无法区分**，于是审计工具自己成了惯犯 ③（静默吞异常）。

    260808 把 `docs/` 拆成子目录时就差点踩中：自测清单检查硬编码读 `DOCS / "开发约定.md"`，
    而那份文档已经移进了 `reference/`。
    """
    if not p.exists():
        raise SystemExit(
            f"[doc_audit] 具名文档不存在：{p.relative_to(ROOT)}\n"
            f"  文档被移动或改名了？请更新本文件顶部的路径常量——\n"
            f"  别让这条检查静默失效（那比没有检查更坏，因为它还会报「对账干净」）。")
    text = p.read_text(encoding="utf-8")
    if len(text) < MIN_REQUIRED_CHARS:
        raise SystemExit(
            f"[doc_audit] 具名文档只剩 {len(text)} 字符：{p.relative_to(ROOT)}\n"
            f"  正文被搬走了？这份 Markdown 是真源，说明书由它生成，不是反过来——\n"
            f"  留一页「正文已并入…」的跳转页会让本脚本的每条检查静默变成永远通过。")
    return text


def _routes() -> set[str]:
    """app.py 的 @app.route 全集（去掉 <var> 参数，只留路径骨架）。"""
    text = _read(SRC / "app.py")
    out = set()
    for m in re.finditer(r'@app\.route\("([^"]+)"', text):
        out.add(re.sub(r"<[^>]+>", "<id>", m.group(1)))
    return out


def _overview_group_gaps(routes: set[str], overview_text: str) -> list[str]:
    """架构总览 §3.1 端点分组表的**组覆盖**（软差异，260912 / issue 260911）。

    端点规格的真源是 API契约.md，第 1 条硬检查只对账那一份；架构总览这张表是**导航层**——
    漏了它不会把读者指去不存在的端点（所以不挡发版），但它是新人和 agent 的第一张地图，
    而契约侧全绿时没有任何机器在看这张表：260911 发现它整组整组地缺了 40+ 条端点
    （快照 / 就地更新 / 外环观测等），症状完全静默。

    判据**只查组、不查端点**：每个 `/api/*` 路由的组前缀（第一段）在 §3.1 正文里出现过就算
    覆盖。因此 `/api/snapshots/*` 这种通配写法天然兼容——同组新增端点不必回改表，新增一个
    **组**（新前缀）才会被提示。段落锚点（`### 3.1` 到下一个 `### `）解析不到时 covered 为空、
    所有组一起报——失效方向是吵，不是静默。
    """
    m = re.search(r"^### 3\.1 .*?$(.*?)(?=^### )", overview_text, re.M | re.S)
    covered = set(re.findall(r"/api/[a-z0-9-]+", m.group(1))) if m else set()
    gaps = set()
    for r in routes:
        if not r.startswith("/api/"):
            continue
        group = "/api/" + r.split("/")[2]
        if group not in covered:
            gaps.add(f"{group}/*（如 {r}）不在架构总览 §3.1 分组表里")
    return sorted(gaps)


def _cli_commands() -> set[str]:
    text = _read(SRC / "cli.py")
    return set(re.findall(r'add_parser\("([a-z_]+)"', text))


def _idx_schema() -> int | None:
    m = re.search(r"^IDX_SCHEMA\s*=\s*(\d+)", _read(SRC / "classifier.py"), re.M)
    return int(m.group(1)) if m else None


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


# ---- 枚举三件套：代码侧真源 ----------------------------------------------------
# 文档维护策略「策略一 SSOT」为这三类各指定了一个权威位置，但此前没有任何东西**验证**
# 文档抄过去的值还对得上。三者都是具名依赖，用 `_read_required` 读（文件被移走要立刻炸，
# 不能像 `_read` 那样返回 "" 让检查静默变成永远通过）。

# ===== 端点标题的机械事实（260904，批二）=====
# 批一修掉的那份分叉复制品（同一端点写了两遍、内容已经不一致）是**结果**不是原因：
# 端点的机械事实靠人手抄进文档，抄一次就多一个会各自演化的副本。原有对账只查
# 「路径存不存在」——**同一个端点写两遍照样满足"提到了"**，方法写错、参数写错一概看不见。
def _route_facts() -> dict[str, dict]:
    """每个路由的 methods 与它真读的查询参数名。

    用 AST 不用正则：`methods=[...]` 与 `request.args.get("x")` 都要按函数体归属，
    正则读不出"这个 args.get 属于哪个视图函数"。
    """
    tree = ast.parse(_read_required(SRC / "app.py"))
    out: dict[str, dict] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        args: set[str] = set()
        for sub in ast.walk(node):
            if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr in ("get", "getlist")
                    and isinstance(sub.func.value, ast.Attribute)
                    and sub.func.value.attr in ("args", "form")
                    and sub.args and isinstance(sub.args[0], ast.Constant)):
                args.add(sub.args[0].value)
        for d in node.decorator_list:
            if not (isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "route"
                    and d.args and isinstance(d.args[0], ast.Constant)):
                continue
            methods = {"GET"}
            for kw in d.keywords:
                if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple)):
                    methods = {e.value for e in kw.value.elts if isinstance(e, ast.Constant)}
            e = out.setdefault(_norm_path(d.args[0].value),
                               {"methods": set(), "args": set(), "funcs": []})
            e["methods"] |= methods
            e["args"] |= args
            e["funcs"].append(node.name)
    return out


def _norm_path(p: str) -> str:
    """路径骨架：`<sid>` / `<id>` 一律归一（契约里统一写 `<id>`，代码里多是 `<sid>`）。"""
    return re.sub(r"<[^>]+>", "<id>", p.rstrip("/?"))


# 端点标题形如：### `GET|POST /api/snapshots/<id>/analysis` — 说明
#               ### `GET /api/snapshots/<id>/subagents[?lane=&step=]` — 说明
#               ### `GET /api/snapshots/<id>/thinking?level=0|1|2&step=N&budget=` — 说明
_HEAD = re.compile(r"^### `([A-Z|]+) (/[^\s`?\[]+)([^`]*)`", re.M)


def _contract_heads(text: str) -> list[dict]:
    """契约里的端点标题 → [{methods, path, args}]。标题是这份文档的**索引**，
    也是唯一一处"每个端点恰好一节"的结构承诺——重复即分叉的开始。"""
    heads = []
    for m in _HEAD.finditer(text):
        heads.append({"methods": set(m.group(1).split("|")),
                      "path": _norm_path(m.group(2)),
                      "args": set(re.findall(r"[?&]([a-z_0-9]+)=", m.group(3))),
                      "raw": f"{m.group(1)} {m.group(2)}{m.group(3)}"})
    return heads


def _error_codes() -> set[str]:
    """代码里真出现过的 `error_code` 取值。三种写法：直接写进响应字面量、异常类的
    `code=`、`raise XError("code", …)`。**跨模块扫 src/**——错误码是端点契约的一部分，
    但生产它的常常不是 app.py（snapshot_pack / updater 各有一批；trajectory 那批
    已随八视图于 260910 删除）。"""
    out: set[str] = set()
    for p in sorted(SRC.glob("*.py")):
        t = _read(p)
        out |= set(re.findall(r'"error_code":\s*"([a-z_0-9]+)"', t))
        out |= set(re.findall(r'\bcode\s*=\s*"([a-z_0-9]+)"', t))
        out |= set(re.findall(r'Error\(\s*"([a-z_0-9]{3,})"', t))
    return out


# markdown 相对链接。反引号里的路径（`docs/x.md`）另有一条检查，那条查的是"提到的文件在不在"；
# 这条查的是"点下去到不到得了"——**两者会各自漏**：260904 把两份文档换目录时，
# 手册里一条同目录写法的兄弟链接（`[报文解读.md](报文解读.md)`）就这么断在那儿，
# 反引号那条完全看不见它。
_MD_LINK = re.compile(r"\[[^\]]*\]\(([^)#\s]+)(?:#[^)\s]*)?\)")


def _dead_links() -> list[str]:
    """指不到东西的相对链接。

    **跳过解析后落在仓库外的**（`../../releases` 这类）：那是 GitHub 的相对写法，
    在网页上能用、在文件系统里本来就不该存在。用"跳出仓库根"当判据而不是维护一张
    白名单——白名单是会腐化的那种东西，判据不是。
    """
    bad = []
    for f in DOC_FILES:
        if not f.exists():
            continue
        for m in _MD_LINK.finditer(_read(f)):
            t = m.group(1)
            if t.startswith(("http://", "https://", "mailto:")):
                continue
            tgt = (f.parent / t).resolve()
            if ROOT not in tgt.parents and tgt != ROOT:
                continue
            if not tgt.exists():
                bad.append(f"{f.relative_to(ROOT)} → {t}")
    return sorted(bad)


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


def _kinds() -> set[str]:
    """`classifier.KIND_ORDER` 是 kind 的单一真源。"""
    m = re.search(r"KIND_ORDER\s*=\s*\(([^)]*)\)",
                  _read_required(SRC / "classifier.py"), re.S)
    return set(re.findall(r'"([a-z_]+)"', m.group(1))) if m else set()


def _err_kinds() -> set[str]:
    """`proxy.py` 里每个 `error.kind` 赋值点。

    其中一个是 f-string：`f"upstream_{status // 100}xx"`。它只在 `status >= 400` 的分支里
    执行，所以实际取值只可能是 4xx / 5xx——**这个展开是硬编码的**，因为正则读不出运行时
    的取值范围。改那个分支的条件（比如开始记 3xx）时必须回来改这里。
    """
    t = _read_required(SRC / "proxy.py")
    out = set(re.findall(r'"kind":\s*"([a-z_0-9]+)"', t))
    if re.search(r'"kind":\s*f"upstream_\{', t):
        out |= {"upstream_4xx", "upstream_5xx"}
    return out


def _doctor_codes() -> set[str]:
    """`doctor.py` 的 `_issue(code, ...)` 首个实参 = 规则 code。"""
    return set(re.findall(r'_issue\(\s*"([a-z_]+)"', _read_required(SRC / "doctor.py")))


_SPECS = ("build.spec", "build-mac.spec")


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


def _lane_kinds() -> set[str]:
    """泳道的 kind（`classifier.build_dag` 里的 `lane_kind`）——**与请求的 kind 是两个枚举**，
    只是恰好都叫 kind。契约里 `"lanes": [{"kind":"main|subagent|aux"}]` 列的是这一个。

    不单独对账它，只是把它并进"已知合法值"全集：首版没有这一步，于是 `aux` 被当成
    err_kind 的幽灵报了出来——文档其实完全正确，是对账工具自己不认识这个枚举。
    """
    t = _read_required(SRC / "classifier.py")
    return set(re.findall(r'lane_kind\s*=\s*"([a-z_]+)"', t))


# ---- 枚举三件套：文档侧声称值 --------------------------------------------------
# **两个方向用两套判据，这是首版写错的地方。**
#
# 首版对两个方向共用一条"反引号斜杠列举"规则，结果一次报出 149 处全是误报——文档里
# `input` / `output` / `cache_read` 这类字段列举、参数列举全是同一个形态，而三类枚举又共用
# 同一份提取结果，于是同一批词被当成三类的幽灵各报一遍。教训：**这些值是 `main` / `other` /
# `connect` 这样的普通英文词，任何不锚定上下文的提取都必然误报**，而误报会毁掉闸门
# （验收线是 0 误报——同 check_refs 的两条判据）。
#
#   幽灵方向（文档列了、代码没有）→ **窄**：只认各自专属的锚点语法，宁可漏报
#   未文档化方向（代码有、文档没列）→ **宽**：只问这个词在文档里出现过没有
#
# 宽窄相反是有道理的：幽灵是硬差异要挡发版，判错代价高；未文档化只是提示，宽匹配
# 让它不至于因为"文档换了种写法提"就虚报。

# 「kind 枚举」这个显式标签所在行里的反引号项（API契约的写法：
#   **kind 枚举**（真源 `src/classifier.py` 的 `KIND_ORDER`）：`main` / `subagent` / …）
_KIND_ANCHOR = re.compile(r"kind\s*枚举[^\n]*")
# 含管道的 JSON 值是全枚举列举：`"kind": "connect|timeout|http_error|…"`
_PIPE_JSON = re.compile(r'"(?:err_)?kind":\s*"([a-z_0-9]+(?:\|[a-z_0-9]+)+)"')
_ERRK_JSON = re.compile(r'"err_kind":\s*"([a-z_0-9]+)"')
# doctor 规则表：| `dead_port_leftover` | error | …
_SEVERITY_ROW = re.compile(r"\|\s*`([a-z_]{4,})`\s*\|\s*(?:error|warning|info)\s*\|")
_CODE_JSON = re.compile(r'"code":\s*"([a-z_]+)"')
# 错误码只认 JSON 字面量形（`"error_code": "a|b|c"`）。散文里反引号包着的 snake_case 太多
# （`delta` / `done` 这些 SSE 事件名就同句出现过），宽匹配必然误报——**宁可少查一点，
# 不可制造误报**，与上面 kind 那条同一条铁律。
_ERRCODE_JSON = re.compile(r'"error_code":\s*"([a-z_0-9|]+)"')


def _doc_enum_claims(text: str) -> dict[str, set[str]]:
    """文档**以枚举语法明确列出**的值，按三类分开。"""
    kinds: set[str] = set()
    for line in _KIND_ANCHOR.findall(text):
        kinds |= set(re.findall(r"`([a-z][a-z_0-9]{2,})`", line))
    errk: set[str] = set(_ERRK_JSON.findall(text))
    for v in _PIPE_JSON.findall(text):
        errk |= set(v.split("|"))
    codes: set[str] = set(_SEVERITY_ROW.findall(text)) | set(_CODE_JSON.findall(text))
    ecodes: set[str] = set()
    for v in _ERRCODE_JSON.findall(text):
        ecodes |= {x for x in v.split("|") if x}
    return {"kind": kinds, "err_kind": errk, "doctor_code": codes, "error_code": ecodes}


def _mentioned_anywhere(text: str, value: str) -> bool:
    """这个枚举值在文档里出现过没有——宽匹配，用于「代码有、文档没列」那一侧。"""
    return re.search(rf"(?<![a-z_0-9]){re.escape(value)}(?![a-z_0-9])", text) is not None


# 第 11 项：引用开发约定的写法。两种形态都锚在「开发约定」这个词上，前面可带 `.md`、反引号、
# markdown 链接的 `](...)`：`开发约定「X」` / `[开发约定](开发约定.md)「X」` / `开发约定.md「X」`。
_GUIDE_REF_HEAD = r"开发约定(?:\.md)?`?(?:\]\([^)\s]*\))?[ \t]*"
_GUIDE_REF_NAME = re.compile(_GUIDE_REF_HEAD + r"「([^」\n]{1,80})」")
_GUIDE_REF_NUM = re.compile(_GUIDE_REF_HEAD + r"(?:的[ \t]*)?(第[一二三四五六七八九十]+节|§\s*\d|不变量\s*\d+)")
_GUIDE_REF_EXT = {".py", ".md", ".html", ".js", ".cjs", ".css", ".yml", ".yaml", ".json"}


def _guide_heading_names(guide_text: str) -> set[str]:
    """开发约定里每个标题的可引用写法：去掉加粗与反引号、去掉「一、」「1. 」这类编号；
    带尾部括注的标题（`（加解析逻辑前先读这节）`）去掉括注的短写法也算。"""
    names = set()
    for h in re.findall(r"^#{2,4}[ \t]+(.+?)[ \t]*$", guide_text, re.M):
        n = _norm_guide_name(h)
        names.add(n)
        names.add(re.sub(r"（[^（）]*）$", "", n).strip())
    return names


def _norm_guide_name(s: str) -> str:
    s = s.replace("**", "").replace("`", "").strip()
    return re.sub(r"^(?:[一二三四五六七八九十]+、|\d+\.[ \t]*)", "", s).strip()


def _check_guide_refs(texts: dict[str, str], names: set[str]) -> list[str]:
    """texts: {相对路径: 正文}。返回「路径:行 → 问题」列表。拆出来是为了自测能喂假数据。"""
    errs = []
    for rel, text in texts.items():
        for i, line in enumerate(text.splitlines(), 1):
            for m in _GUIDE_REF_NUM.finditer(line):
                errs.append(f"{rel}:{i} → 按节号引用「{m.group(1)}」，改写小节标题")
            for m in _GUIDE_REF_NAME.finditer(line):
                if _norm_guide_name(m.group(1)) not in names:
                    errs.append(f"{rel}:{i} → 开发约定里没有标题「{m.group(1)}」")
    return errs


def _guide_ref_errors() -> list[str]:
    """扫仓库里会被人或 AI 读到的代码与文档。生成物不是正文、
    开发约定自己内部用「」引标题不带前缀、本脚本里有正则字面量，这几处不扫。"""
    names = _guide_heading_names(_guide_all_text())
    files = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "CLAUDE.md"]
    for d in ("src", "tests", "tools", "docs", ".github"):
        files += [p for p in (ROOT / d).rglob("*") if p.is_file() and p.suffix in _GUIDE_REF_EXT]
    skip = {GUIDE_REF_EXAMPLES.resolve(), pathlib.Path(__file__).resolve()}
    texts = {}
    for p in files:
        if not p.exists() or p.resolve() in skip:
            continue
        parts = set(p.relative_to(ROOT).parts)
        if parts & {"__pycache__", "vendor", "fonts"} or p.name == "_version.py":
            continue
        texts[p.relative_to(ROOT).as_posix()] = _read(p)
    return _check_guide_refs(texts, names)


def _document_texts(paths: list[pathlib.Path], root: pathlib.Path) -> dict[str, str]:
    """同名的设计与开发文档必须各自保留；键也用于精确限定拟议规格的豁免。"""
    return {p.relative_to(root).as_posix(): _read(p) for p in paths if p.exists()}


def _repo_path_exists(relative: str) -> bool:
    return (ROOT / relative).exists()


def _planned_path_errors(doc_text: dict[str, str]) -> list[str]:
    """精确声明不能在文档删掉引用或新入口已实现后继续留作永久豁免。"""
    errors = []
    for doc, paths in PLANNED_PATHS.items():
        for path in sorted(paths):
            if f"`{path}`" not in doc_text.get(doc, ""):
                errors.append(f"{doc} → {path}：计划路径已无正文引用，请撤下声明")
            elif _repo_path_exists(path):
                errors.append(f"{doc} → {path}：计划文件已创建，请撤下声明并按现行文件核对")
    return errors


def audit() -> dict:
    for path in REQUIRED_DOCS:
        _read_required(path)
    routes, cmds, schema = _routes(), _cli_commands(), _idx_schema()
    doc_text = _document_texts(DOC_FILES, ROOT)
    doc_text["src/app.py(_AI_GUIDE_FALLBACK)"] = _read(GUIDE_FALLBACK)
    joined = "\n".join(doc_text.values())

    # 1. 端点：代码有、契约没写。**只认 API契约.md**——开发约定「文档维护：一个事实只在一处定义」指定它是端点的
    #    单一真源，"某份文档里提过"不算数（/api/grep 与 /api/stats 就是这么漏的：
    #    AI_USAGE 有、契约没有，union 式对账查不出来）。
    contract = doc_text.get("docs/使用/API契约.md", "")
    undocumented = sorted(r for r in routes if r.startswith("/api") and r not in contract)
    # 端点表里写了、代码却没有（改名/删除后遗留）。散文里的通配写法（`/api/proxy/*`）
    # 和上游地址片段（`…:5051/api/anthropic`）不是端点引用，按前缀命中真路由就放过。
    # (?<![:\w]) 挡掉完整 URL 里的路径片段（`http://127.0.0.1:5051/api/anthropic` 是上游地址
    # 举例，不是本服务的端点引用）。
    #
    # 「不是本服务的端点引用」有**两层**，别只修撞见的那层（惯犯 ⑦）：上面那个先行断言管的是
    # 「长得像 URL 的」，EXTERNAL_ENDPOINTS 管的是「长得完全像本项目端点、只是主语不是本项目」
    # ——同类工具构建手册的主题就是给别的 agent 工具做分析器，写到它们的端点是常态。
    joined_current = "\n".join(v for k, v in doc_text.items() if k not in DRAFT_05)
    mentioned = set(re.findall(r"(?<![:\w])`?(/api/[a-zA-Z0-9_/<>-]+)", joined_current))
    ghost_routes = sorted(
        m for m in mentioned
        if m not in EXTERNAL_ENDPOINTS
        and re.sub(r"<[^>]+>", "<id>", m.rstrip("/?")) not in routes
        and not m.endswith("<id>")
        and not any(r.startswith(m.rstrip("/")) for r in routes))
    # 白名单防腐：万一本项目将来真加了同名端点，这条豁免会让对账对它永远闭嘴。
    # 命中即报硬差异，提示删掉该条——**检查本身也要被检查**，代价一行。
    stale_external = sorted(EXTERNAL_ENDPOINTS & set(routes))

    # 2. CLI 子命令
    # 命中形式：`list --date …`（表格里的用法行）/ `list` / `cli.py list …`
    undocumented_cmds = sorted(c for c in cmds
                               if not re.search(rf"`{c}[ `]|cli\.py.{{0,40}}\b{c}\b", joined))

    # 3. 文档提到的仓库文件是否存在
    missing_paths = []
    _cands = []
    for name, text in doc_text.items():
        for m in re.finditer(r"`((?:src|tests|tools|docs)/[A-Za-z0-9_./-]+\.(?:py|md|html))`", text):
            if not _repo_path_exists(m.group(1)):
                _cands.append({"doc": name, "path": m.group(1)})
    # 生成物（gitignore 的）不算断链：仓库里本来就没有，文档提它是在讲构建机制
    _ignored = _git_ignored(sorted({c["path"] for c in _cands}))
    missing_paths = [c for c in _cands if c["path"] not in _ignored
                     and c["path"] not in PLANNED_PATHS.get(c["doc"], set())]
    planned_path_errors = _planned_path_errors(doc_text)
    dead_links = _dead_links()

    # 4. 文档里**断言当前值**的 IDX_SCHEMA（`IDX_SCHEMA = N`）。历史叙述（`9→10`、
    #    `IDX_SCHEMA=6 起`）是对的，不该报——只有"当前是 N"会误导下一个读者。
    schema_drift = []
    for name, text in doc_text.items():
        for m in re.finditer(r"IDX_SCHEMA`?\s*=\s*(\d+)", text):
            if schema is None or int(m.group(1)) == schema:
                continue
            tail = text[m.end():m.end() + 4]
            if "起" in tail or "→" in tail:      # "自 N 起" / "N→M"：历史，不是当前值
                continue
            schema_drift.append({"doc": name, "says": int(m.group(1)), "code": schema,
                                 "ctx": text[max(0, m.start() - 40):m.end() + 20].replace("\n", " ")})

    # 5. 自测命令对应文件存在吗
    missing_selftests = []
    for m in re.finditer(r"uv run python ((?:src|tests|tools)/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py)", _guide_all_text()):
        if not (ROOT / m.group(1)).exists():
            missing_selftests.append(m.group(1))

    # 6. 枚举三件套：kind / err_kind / doctor rule code
    #    幽灵值（文档列了、代码没有）是硬差异——agent 会照着分支处理一个永远不出现的值，
    #    人会去找一条不存在的规则。未文档化（代码有、文档没列）是软的，与端点同判据。
    kinds, err_kinds, dcodes = _kinds(), _err_kinds(), _doctor_codes()
    ecodes = _error_codes()
    claims = _doc_enum_claims(joined_current)
    all_code_enums = kinds | err_kinds | dcodes | _lane_kinds() | ecodes

    enums = []
    for label, code_set in (("kind", kinds), ("err_kind", err_kinds),
                            ("doctor_code", dcodes)):
        # 幽灵 = 文档以枚举语法列出、却不属于**任何一类**的代码真源。减去全集而不只是本类，
        # 是因为锚点之间仍会串味（`"kind": "connect|…"` 那行列的其实是 err_kind 的值）。
        # 代价：把 err_kind 的值误写进 kind 的枚举表这种错查不出来——但那种错很罕见，
        # 而误报会让整个闸门被绕过。**宁可漏一种罕见错，不可制造常见误报。**
        ghosts = sorted(claims[label] - all_code_enums)
        # 未文档化用宽匹配：文档里压根没出现过这个词才算
        missing = sorted(v for v in code_set if not _mentioned_anywhere(joined_current, v))
        enums.append({"enum": label, "ghost": ghosts, "undocumented": missing})
    # `error_code` **只报幽灵、不报未文档化**：代码里有 60+ 个错误码，绝大多数是内部分支，
    # 全列出来是一张没人会看的清单——软差异存在的意义是"提示人做判断"，一张 50 行的
    # 清单提示不了任何判断，只会把真正该看的两三行淹掉。
    enums.append({"enum": "error_code",
                  "ghost": sorted(claims["error_code"] - all_code_enums),
                  "undocumented": []})

    # 8. 端点标题的机械事实（260904 批二）：**标题是这份文档的索引**，也是唯一一处
    #    "每个端点恰好一节"的结构承诺。原有对账只查路径存不存在——写两遍照样算"提到了",
    #    批一那份分叉复制品就是这么长出来的；方法/查询参数写错更是一概看不见。
    rfacts = _route_facts()
    heads = _contract_heads(contract)
    seen_heads: dict[tuple, int] = {}
    ghost_methods, ghost_query = [], []
    documented_methods: dict[str, set] = {}
    for h in heads:
        for meth in h["methods"]:
            seen_heads[(meth, h["path"])] = seen_heads.get((meth, h["path"]), 0) + 1
        documented_methods.setdefault(h["path"], set()).update(h["methods"])
        f = rfacts.get(h["path"])
        if not f:
            continue    # 路径本身不存在 → 幽灵端点那条已经报了，不重复报同一件事
        real = f["methods"] - {"HEAD", "OPTIONS"}   # Flask 隐式补的，文档不写是对的
        if h["methods"] - real:
            ghost_methods.append(f"{h['raw']} → 代码只有 {'/'.join(sorted(real))}")
        if h["args"] - f["args"]:
            ghost_query.append(f"{h['raw']} → 代码不读 {', '.join(sorted(h['args'] - f['args']))}")
    dup_heads = [f"{m} {p}（{n} 节）" for (m, p), n in sorted(seen_heads.items()) if n > 1]
    # 软：代码有、标题没写的方法。GET/POST 分两节写是合法的（`/api/config` 就是），
    # 所以按 (方法, 路径) 判重、按路径合并方法集——两个口径缺一不可。
    undocumented_methods = []
    for p, f in sorted(rfacts.items()):
        if not p.startswith("/api") or p not in documented_methods:
            continue
        miss = (f["methods"] - {"HEAD", "OPTIONS"}) - documented_methods[p]
        if miss:
            undocumented_methods.append(f"{p} 少写 {'/'.join(sorted(miss))}")

    # 7. PyInstaller spec：打包源路径是否存在 + 两份 spec 是否分叉
    specs = _spec_facts()
    spec_missing = sorted({f"{name} → {d}" for name, f in specs.items()
                           for d in f["datas"] if not (ROOT / d).exists()})
    a, b = specs.get("build.spec", {}), specs.get("build-mac.spec", {})
    spec_divergence = []
    if a and b:
        if a["datas"] != b["datas"]:
            spec_divergence.append(
                f"datas 不一致：build.spec={a['datas']} / build-mac.spec={b['datas']}")
        if a["hidden"] != b["hidden"]:
            spec_divergence.append(
                f"显式 hiddenimports 不一致：build.spec={a['hidden']} / build-mac.spec={b['hidden']}")
        for name, f in ((n, specs[n]) for n in _SPECS if n in specs):
            if not f.get("version_res"):
                spec_divergence.append(
                    f"{name} 没有引入 tools/build/version_res.py —— 该平台的产物在程序外看不到版本号")

    changelog_wrapped = _changelog_style()
    changelog_layout = _changelog_layout()
    bq = _blockquote_style()
    overview = doc_text.get("docs/设计/架构总览.md", "")
    # 旧分组表是可选的导航形式，0.5 已由公共接口登记取代。若仍声明旧表就完整对账；
    # 没有旧表不等于当前路由全都漏写。工作区规划不在默认检查范围，结果中明确标注未检查。
    legacy_overview = bool(re.search(r"^### 3\.1 ", overview, re.M))
    overview_gaps = _overview_group_gaps(routes, overview) if legacy_overview else []

    return {
        "routes": len(routes), "cli_commands": len(cmds), "idx_schema": schema,
        "changelog_hard_wrapped": changelog_wrapped,
        "changelog_layout": changelog_layout,
        "rhetorical_blockquotes": bq,
        "enums": enums,
        "spec_missing_datas": spec_missing,
        "spec_divergence": spec_divergence,
        "undocumented_routes": undocumented,
        "duplicate_endpoint_sections": dup_heads,
        "ghost_methods": ghost_methods,
        "ghost_query_args": ghost_query,
        "undocumented_methods": undocumented_methods,
        "ghost_routes": ghost_routes,
        "stale_external_endpoints": stale_external,
        "uncovered_route_groups": overview_gaps,
        "route_group_check": "legacy_table" if legacy_overview else "not_in_program_scope",
        "scope": "程序使用说明、开发约定和源码事实；未检查 planning 的需求、设计、参考或测试方案",
        "undocumented_cli": undocumented_cmds,
        "missing_paths": missing_paths,
        "planned_path_errors": planned_path_errors,
        "dead_links": dead_links,
        "idx_schema_drift": schema_drift,
        "missing_selftest_files": sorted(set(missing_selftests)),
        "guide_ref_errors": _guide_ref_errors(),
        "tokens": _theme_tokens(),
        "note": ("硬差异（ghost_routes / dead_links / duplicate_endpoint_sections / ghost_methods / "
                 "ghost_query_args / missing_paths / planned_path_errors / idx_schema_drift / "
                 "missing_selftest_files / guide_ref_errors / changelog_hard_wrapped / changelog_layout / "
                 "tokens.theme_gaps / tokens.shared_leaked / "
                 "tokens.unresolved_refs）"
                 "是文档说错了，会挡发版；软差异（undocumented_*、uncovered_route_groups、dead_tokens）只是文档没写，"
                 "有意不公开的内部端点会一直待在那里，人判断。看 `ok` 字段，别猜退出码。"),
    }


def _rows(r: dict) -> tuple[list, list]:
    """把九类差异分成「挡发版的」和「只报告的」两组。

    **判据只有一句：文档说了一件代码里不成立的事，还是代码有的东西文档没说。**

    前者（硬）会主动误导读者——照着文档去调一个不存在的端点、点一条断链、信一个过期的
    `IDX_SCHEMA`、按清单跑一个不存在的自测文件。后者（软）只是覆盖不全，读者顶多查不到，
    不会被骗，而且**有意不写进文档的内部端点会永远待在这一类里**。

    这个区分是这个脚本能变成硬门的前提。原先它退出码永远 0，理由正是"差异 ≠ 错误、判断留给
    人"——那个理由对软类成立、对硬类不成立。如果不分类就一律 exit 1，第一个内部端点就会卡住
    发版，接着有人会在 CI 里加 `|| true`，**闸门就永久失效了**——这比没有闸门更糟，因为它还
    挂在那里冒充防线。
    """
    tk = r["tokens"]
    hard = [("文档提到但代码没有的端点", r["ghost_routes"]),
            ("文档指向的不存在文件", [f"{x['doc']} → {x['path']}" for x in r["missing_paths"]]),
            ("计划路径声明已失效", r.get("planned_path_errors", [])),
            ("点下去到不了的相对链接", r.get("dead_links", [])),
            ("IDX_SCHEMA 数值不一致", [f"{x['doc']} 写 {x['says']}，代码 {x['code']}"
                                       for x in r["idx_schema_drift"]]),
            ("自测清单里不存在的文件", r["missing_selftest_files"]),
            # 归硬类：指错的引用会把读者带到一节不相干的内容上，照着做就会做错。
            ("指错或按节号写的开发约定引用", r.get("guide_ref_errors", [])),
            ("某套外观缺取值的 token（会变成隐形字）", [f"{g['theme']} 缺 {', '.join(g['missing'])}"
                                                        for g in tk["theme_gaps"]]),
            ("共用块与深色块重复定义的 token", tk["shared_leaked"]),
            # 归硬类的理由与缺取值同源：两者都没有任何运行时反馈。缺取值是"某套外观变深色块"，
            # 这个是"整条声明作废、颜色继承父级"——后者更隐蔽，因为三套外观一起失效。
            ("引用了但没定义、也没写 fallback 的 token（整条声明作废）", tk["unresolved_refs"]),
            ("spec 要打包的文件不存在", r.get("spec_missing_datas", [])),
            ("两份 spec 分叉了", r.get("spec_divergence", [])),
            # 白名单过期：本项目真加了同名端点，那条外部豁免必须删，否则它会让对账对这个
            # 端点永远闭嘴。归硬类是因为后果与幽灵端点同源——判据带着一条静默的例外在跑。
            ("已成真路由、该从 EXTERNAL_ENDPOINTS 删掉的豁免",
             r.get("stale_external_endpoints", []))]
    # 只约束机械折行，不把说明问题所需的正文长度当成缺陷。
    hard += [("CHANGELOG 里的硬折行", r.get("changelog_hard_wrapped", [])),
             ("变更记录分层不合口径", r.get("changelog_layout", [])),
             ("docs/ 里的修辞性引用块", r.get("rhetorical_blockquotes", []))]
    hard += [("同一端点在契约里写了不止一节（分叉的开始）", r.get("duplicate_endpoint_sections", [])),
             ("端点标题声明了代码没有的方法", r.get("ghost_methods", [])),
             ("端点标题声明了代码不读的查询参数", r.get("ghost_query_args", []))]
    hard += [(f"文档列了但代码没有的 {e['enum']} 值", e["ghost"])
             for e in r.get("enums", [])]
    soft = [("文档里没提到的端点", r["undocumented_routes"]),
            ("端点标题没写全的方法", r.get("undocumented_methods", [])),
            ("架构总览 §3.1 没提到的端点分组", r.get("uncovered_route_groups", [])),
            ("文档里没提到的 CLI 子命令", r["undocumented_cli"]),
            ("定义了但无人引用的 token", tk["dead_tokens"])]
    soft += [(f"代码有但文档没列的 {e['enum']} 值", e["undocumented"])
             for e in r.get("enums", [])]
    return hard, soft


def main() -> None:
    r = audit()
    hard, soft = _rows(r)
    n_hard = sum(len(v) for _, v in hard)
    r["ok"] = n_hard == 0          # 与 CLI 各子命令同惯例：agent 看 ok，不猜退出码语义

    if "--json" in sys.argv:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        # --json 同样遵守退出码，否则 CI 里换个 --json 就悄悄绕过了闸门
        raise SystemExit(0 if r["ok"] else 1)

    tk = r["tokens"]
    print(f"检查范围：{r['scope']}")
    print(f"代码事实：{r['routes']} 个路由 / {r['cli_commands']} 个 CLI 子命令 / "
          f"IDX_SCHEMA={r['idx_schema']} / 语义 token "
          f"{tk['counts']['shared']} 共用 + {tk['counts']['dark']} 深色"
          f"（classic {tk['counts']['classic']} / light {tk['counts']['light']}）\n")

    for title, items in hard:
        if items:
            print(f"[FAIL {len(items)}] {title}")
            for it in items:
                print("   -", it)
    n_soft = sum(len(v) for _, v in soft)
    if n_soft:
        print(f"\n以下 {n_soft} 项**不挡发版**，是提示：代码有、文档没写。"
              f"有意不公开的内部端点/子命令会一直待在这里，人判断。")
        for title, items in soft:
            if items:
                print(f"[提示 {len(items)}] {title}")
                for it in items:
                    print("   -", it)

    if r["ok"]:
        print("\n对账通过：没有任何「文档说了代码里不成立的事」。" if n_soft
              else "对账干净：清单上每一项都没有差异。")
    else:
        print(f"\n对账失败：{n_hard} 处文档与代码矛盾。这些会直接误导读者，修完再发版。")
    raise SystemExit(0 if r["ok"] else 1)


def _selftest() -> int:
    """给 token 检查造两个反例，确认它真的会报——检查本身不被验证，就是下一个"存在但不生效"
    的守卫（本项目的惯犯 bug 之一）。不碰真文件，只对字符串跑一遍解析。"""
    import tempfile
    real = (SRC / "templates" / "index.html").read_text(encoding="utf-8")
    broken = real.replace("--focus-ring:rgba(166,107,19,0.45);", "", 1)   # classic 去掉一个
    tmp = pathlib.Path(tempfile.mkdtemp()) / "index.html"
    tmp.write_text(broken, encoding="utf-8")
    orig = globals()["SRC"]
    try:
        globals()["SRC"] = tmp.parent.parent          # 让 _theme_tokens 读到临时文件
        (tmp.parent.parent / "templates").mkdir(exist_ok=True)
        (tmp.parent.parent / "templates" / "index.html").write_text(broken, encoding="utf-8")
        gaps = _theme_tokens()["theme_gaps"]
    finally:
        globals()["SRC"] = orig
    ok = any(g["theme"] == "classic" and "--focus-ring" in g["missing"] for g in gaps)
    print("[token 检查自测]", "PASS 缺失能被检出" if ok else "FAIL 缺失没被检出")

    # 第二个反例（260826）：把一处引用改成没人定义的名字，确认"隐形失效"这一类真会响。
    # 复刻的是分析视图那 21 处空转的形状——它当年没被任何检查抓到，正是因为这一类不存在。
    broken2 = real.replace("color:var(--paper-text);", "color:var(--paper-txt);", 1)
    assert broken2 != real, "反例没造出来：--paper-text 的引用点变了，改这里"
    try:
        globals()["SRC"] = tmp.parent.parent
        (tmp.parent.parent / "templates" / "index.html").write_text(broken2, encoding="utf-8")
        unresolved = _theme_tokens()["unresolved_refs"]
    finally:
        globals()["SRC"] = orig
        (tmp.parent.parent / "templates" / "index.html").write_text(real, encoding="utf-8")
    ok2 = "--paper-txt" in unresolved
    print("[无定义引用自测]", "PASS 隐形失效能被检出" if ok2 else "FAIL 隐形失效没被检出")
    ok = ok and ok2

    # 门本身也要被验证：分类错了（把硬差异归进软类）闸门就形同虚设，而它照样打印
    # 「对账通过」——正是本项目惯犯 ③「静默失效」的形状，且这次犯在守卫自己身上。
    base = {"routes": 0, "cli_commands": 0, "idx_schema": 1,
            "undocumented_routes": [], "ghost_routes": [], "undocumented_cli": [],
            "missing_paths": [], "idx_schema_drift": [], "missing_selftest_files": [],
            "stale_external_endpoints": [],
            "duplicate_endpoint_sections": [], "ghost_methods": [], "ghost_query_args": [],
            "dead_links": [],
            "undocumented_methods": [],
            "tokens": {"counts": {}, "theme_gaps": [], "shared_leaked": [], "dead_tokens": [],
                       "unresolved_refs": []}}

    # 外部端点白名单的两种腐化，各查一次（260809）。豁免是判据上开的口子，开了就得看住：
    #   ① 死条目——文档早就不提它了，白名单却还留着，下次有人看到会以为这个豁免仍有意义；
    #   ② 过期条目——本项目真加了同名端点，豁免会让对账对它永远闭嘴（下面 n_hard 那条断言）。
    _docs_joined = "\n".join(_read(p) for p in DOC_FILES)
    dead_ext = sorted(e for e in EXTERNAL_ENDPOINTS if e not in _docs_joined)
    print("[外部端点白名单]",
          "PASS 每条都仍被文档引用" if not dead_ext else f"FAIL 死条目（该删）{dead_ext}")
    ok = ok and not dead_ext

    def n_hard(**over):
        d = {**base, **over}
        return sum(len(v) for _, v in _rows(d)[0])

    cases = [
        ("幽灵端点挡", n_hard(ghost_routes=["/api/gone"]) == 1),
        ("断链挡", n_hard(missing_paths=[{"doc": "x.md", "path": "docs/nope.md"}]) == 1),
        ("失效计划路径声明挡", n_hard(planned_path_errors=["x.md → src/gone.py"]) == 1),
        ("IDX_SCHEMA 漂移挡", n_hard(idx_schema_drift=[{"doc": "x", "says": 1, "code": 2}]) == 1),
        ("缺失自测文件挡", n_hard(missing_selftest_files=["src/nope.py"]) == 1),
        ("缺 token 取值挡",
         n_hard(tokens={**base["tokens"], "theme_gaps": [{"theme": "light", "missing": ["--x"]}]}) == 1),
        ("外部端点豁免过期挡", n_hard(stale_external_endpoints=["/api/anthropic/v1/messages"]) == 1),
        ("无定义引用挡",
         n_hard(tokens={**base["tokens"], "unresolved_refs": ["--nope"]}) == 1),
        ("断掉的相对链接挡", n_hard(dead_links=["docs/x.md → nope.md"]) == 1),
        ("重复端点小节挡", n_hard(duplicate_endpoint_sections=["GET /api/x（2 节）"]) == 1),
        ("幽灵方法挡", n_hard(ghost_methods=["POST /api/x → 代码只有 GET"]) == 1),
        ("幽灵查询参数挡", n_hard(ghost_query_args=["GET /api/x?zz= → 代码不读 zz"]) == 1),
        ("方法没写全不挡（软）", n_hard(undocumented_methods=["/api/x 少写 POST"]) == 0),
        # 反向：软差异**不该**挡，否则第一个内部端点就卡住发版
        ("未登记端点不挡", n_hard(undocumented_routes=["/api/internal"]) == 0),
        ("未登记子命令不挡", n_hard(undocumented_cli=["secret"]) == 0),
        ("死 token 不挡",
         n_hard(tokens={**base["tokens"], "dead_tokens": ["--unused"]}) == 0),
        ("指错的开发约定引用挡", n_hard(guide_ref_errors=["x.py:1 → 开发约定里没有标题「乙」"]) == 1),
    ]
    # 260927：设计/开发有同名文件。既不能覆盖正文，也不能把 basename 豁免扩到开发规矩。
    # 通过 audit 的真实端点/枚举分支验证反例，不只验证白名单字符串本身。
    from unittest.mock import patch
    with tempfile.TemporaryDirectory(prefix="ccwa-doc-audit-") as directory:
        fixture_root = pathlib.Path(directory)
        fixture_docs = {
            "docs/设计/录制与存储.md":
                "`/api/audit_future`\n**kind 枚举**：`audit_future_kind` / `other`。",
            "docs/开发/录制与存储.md":
                "`/api/audit_current`\n**kind 枚举**：`audit_current_kind` / `main`。",
            "docs/设计/旧代码分析.md":
                "`/api/audit_legacy`\n**kind 枚举**：`audit_legacy_kind` / `main`。",
            "docs/使用/API契约.md": "# 当前契约没有列出 config",
            "docs/设计/API契约.md": "`/api/config`",
            "docs/设计/架构总览.md": "### 3.1 表\n`/api/config/*`\n### 3.2 下\n"
                "`src/main.py`、`src/ccwa/entry.py`、`src/unplanned.py`\n[新入口](../../src/main.py)",
            "docs/设计/工程与实施.md": "`src/main.py`",
            "docs/开发/架构总览.md": "### 3.1 表\n`/api/audit_override/*`\n### 3.2 下\n`src/main.py`",
        }
        fixture_paths = []
        for relative, content in fixture_docs.items():
            path = fixture_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            fixture_paths.append(path)
        texts = _document_texts(fixture_paths, fixture_root)
        fallback = fixture_root / "fallback.py"
        fallback.write_text("", encoding="utf-8")
        fixture_plans = {
            "docs/设计/架构总览.md": {"src/main.py", "src/ccwa/entry.py"},
            "docs/设计/工程与实施.md": {"src/main.py"},
        }
        with patch(__name__ + "._document_texts", return_value=texts.copy()), \
                patch(__name__ + ".GUIDE_FALLBACK", fallback), \
                patch(__name__ + "._repo_path_exists", side_effect=lambda p: (fixture_root / p).exists()), \
                patch(__name__ + ".PLANNED_PATHS", fixture_plans):
            fixture_result = audit()
        with patch(__name__ + ".ROOT", fixture_root), patch(__name__ + ".DOC_FILES", fixture_paths), \
                patch(__name__ + ".PLANNED_PATHS", fixture_plans):
            fixture_dead_links = _dead_links()
            referenced_plans = _planned_path_errors(texts)
            missing_plan_refs = _planned_path_errors({})
            (fixture_root / "src").mkdir()
            (fixture_root / "src/main.py").write_text("", encoding="utf-8")
            implemented_plans = _planned_path_errors(texts)
        subprocess.run(["git", "init", "-q", str(fixture_root)], check=True, capture_output=True)
        (fixture_root / ".gitignore").write_text("generated/*.py\n生成物/*.py\n", encoding="utf-8")
        batch_paths = ["generated/with space.py", "src/not-ignored.py", "生成物/中文.py"]
        with patch(__name__ + ".ROOT", fixture_root):
            batch_ignored = _git_ignored(batch_paths)
            reverse_ignored = _git_ignored(list(reversed(batch_paths)))
        fixture_enums = next(e for e in fixture_result["enums"] if e["enum"] == "kind")
        cases += [
            ("同名文档按相对路径分别保存", texts == fixture_docs),
            ("只有精确设计名单免拟议端点", "/api/audit_future" not in fixture_result["ghost_routes"]),
            ("同名开发文档仍检出幽灵端点", "/api/audit_current" in fixture_result["ghost_routes"]),
            ("旧代码分析仍核对当前端点", "/api/audit_legacy" in fixture_result["ghost_routes"]),
            ("拟议枚举不误免开发及旧代码枚举",
             set(fixture_enums["ghost"]) == {"audit_current_kind", "audit_legacy_kind"}),
            ("只在拟议规格出现的枚举仍属当前缺项", "other" in fixture_enums["undocumented"]),
            ("端点缺项只认使用契约而非同名设计或混合正文",
             "/api/config" in fixture_result["undocumented_routes"]),
            ("分组覆盖只读指定设计架构总览",
             fixture_result["route_group_check"] == "legacy_table"
             and not any(g.startswith("/api/config/*") for g in fixture_result["uncovered_route_groups"])
             and any(g.startswith("/api/proxy/*") for g in fixture_result["uncovered_route_groups"])),
            ("精确计划路径只免指定文档声明",
             not any(c["doc"].startswith("docs/设计/") and c["path"] in {"src/main.py", "src/ccwa/entry.py"}
                     for c in fixture_result["missing_paths"])),
            ("计划文档里的普通缺失路径仍报错",
             {"doc": "docs/设计/架构总览.md", "path": "src/unplanned.py"} in fixture_result["missing_paths"]),
            ("其他文档引用计划路径仍报错",
             {"doc": "docs/开发/架构总览.md", "path": "src/main.py"} in fixture_result["missing_paths"]),
            ("计划路径不豁免真实 Markdown 断链",
             any("../../src/main.py" in link for link in fixture_dead_links)),
            ("计划声明必须仍被引用且尚未创建",
             not referenced_plans and bool(missing_plan_refs) and bool(implemented_plans)),
            ("批量 gitignore 不丢首项中文或空格路径",
             batch_ignored == {"generated/with space.py", "生成物/中文.py"}),
            ("批量 gitignore 结果与输入顺序无关", reverse_ignored == batch_ignored),
        ]
    # 第 11 项：拿真开发约定的标题喂三种写法，确认合法的放行、写错的和按节号的都报。
    _gn = _guide_heading_names(_guide_all_text())
    _gr = _check_guide_refs({
        "ok.py": "见开发约定「测危险路径不许动真配置」；[开发约定](x.md)「一、安全底线（绝不破坏）」；"
                 "开发约定.md「外部事实从哪里查（加解析逻辑前先读）」；开发约定「1. 代理路径只改 `ANTHROPIC_BASE_URL` 一个字段」",
        "bad.py": "见开发约定「根本没有这一节」",
        "num.md": "见开发约定第五节；[开发约定.md](x.md) 不变量 10；开发约定.md §2.5",
    }, _gn)
    cases += [
        ("合法的小节标题引用放行", not [e for e in _gr if e.startswith("ok.py")]),
        ("不存在的标题能检出", sum(e.startswith("bad.py") for e in _gr) == 1),
        ("三种节号引用都能检出", sum(e.startswith("num.md") for e in _gr) == 3),
        ("真实仓库零错误引用", _guide_ref_errors() == []),
    ]
    for name, passed in cases:
        print("[闸门分类]", ("PASS " if passed else "FAIL ") + name)
        ok = ok and passed

    # 枚举对账：提取器要认得真源、幽灵要能检出、合法值不许被误报
    allc = _kinds() | _err_kinds() | _doctor_codes() | _lane_kinds()
    fake = "**kind 枚举**（真源 `src/classifier.py`）：`main` / `subagent` / `ghost_kind`。"
    ecases = [
        ("kind 真源可提取", {"main", "subagent", "other"} <= _kinds()),
        ("err_kind 含动态展开的 upstream_4xx/5xx",
         {"upstream_4xx", "upstream_5xx", "connect"} <= _err_kinds()),
        ("doctor code 可提取", "effort_max_rejected_upstream" in _doctor_codes()),
        ("幽灵枚举能检出",
         sorted(_doc_enum_claims(fake)["kind"] - allc) == ["ghost_kind"]),
        # 回归：`aux` 是 lane kind，首版把它报成了 err_kind 的幽灵——文档没错，是工具
        # 不认识第四个枚举。合法值被报成硬差异会直接卡住发版。
        ("lane kind aux 不算幽灵", "aux" in allc),
        # 回归：首版用一条通用的「反引号斜杠列举」判据，把文档里的字段列举全当成枚举，
        # 一次报出 149 处误报。这条守住真实文档必须零幽灵。
        ("真实文档零幽灵", all(not e["ghost"] for e in audit()["enums"])),
        # 回归：CI 首跑抓到 `src/_version.py`——CI 从 tag 生成、仓库里没有，本地却存在，
        # 于是这条差异只在干净 checkout 里现身。生成物不算断链。
        ("gitignore 的生成物被豁免", _git_ignored(["src/_version.py"]) == {"src/_version.py"}),
        ("真实多路径查询只豁免生成版本文件",
         _git_ignored(["src/_version.py", "src/main.py", "src/ccwa/entry.py"]) == {"src/_version.py"}),
        ("普通缺失文件不被豁免", _git_ignored(["docs/definitely-not-here.md"]) == set()),
        ("真实计划路径声明仍有效", not _planned_path_errors(_document_texts(DOC_FILES, ROOT))),
    ]
    # 端点标题的机械事实（260904 批二）：提取器要真读到东西，三条硬检查各造一个反例。
    # 读空了检查就静默变成永远通过——本项目惯犯 ③ 犯在守卫自己身上的形状。
    _rf = _route_facts()
    _fake_doc = ("### `GET|POST /api/config` — 甲\n\n"
                 "### `GET /api/config` — 乙\n\n"
                 "### `GET /api/dag?date=&nope=` — 丙\n")
    _fh = _contract_heads(_fake_doc)
    _seen: dict = {}
    for _h in _fh:
        for _m in _h["methods"]:
            _seen[(_m, _h["path"])] = _seen.get((_m, _h["path"]), 0) + 1
    ecases += [
        ("路由方法可提取", _rf.get("/api/config", {}).get("methods") == {"GET", "POST"}),
        ("查询参数可提取", "date" in _rf.get("/api/dag", {}).get("args", set())),
        ("标题解析出方法与路径", {h["path"] for h in _fh} == {"/api/config", "/api/dag"}),
        ("重复小节能算出来", _seen[("GET", "/api/config")] == 2),
        ("标题里的查询参数解析得到",
         next(h["args"] for h in _fh if h["path"] == "/api/dag") == {"date", "nope"}),
        ("幽灵查询参数能检出",
         bool(next(h["args"] for h in _fh if h["path"] == "/api/dag") - _rf["/api/dag"]["args"])),
        # 回归：真实契约必须零幽灵——260904 加这条检查时它抓到过一处真错
        #（`GET|POST /semantic` 的 POST 其实在 `/trajectory` 上；两个端点均已随八视图
        # 于 260910 删除，基线随之更新），修完才允许留在基线里。
        ("真实契约零幽灵方法与参数",
         not audit()["ghost_methods"] and not audit()["ghost_query_args"]),
        ("真实契约每个端点只占一节", not audit()["duplicate_endpoint_sections"]),
        ("error_code 真源可提取", {"not_capture", "bad_json"} <= _error_codes()),
        # 链接检查：解析器要真读到链接（读空了就静默变成永远通过），
        # 且仓库外的 GitHub 相对写法不许被误报成断链。
        ("markdown 链接解析得到", len(_MD_LINK.findall(_read(DOCS / "README.md"))) > 0),
        ("仓库外的相对写法不算断链",
         not any("releases" in x for x in _dead_links())),
        ("真实文档零断链", not _dead_links()),
    ]
    # 旧表的判据用正反例保留；当前 0.5 架构不再承诺这张导航表，不能要求它恢复旧节号。
    # 工作区设计须显式另跑 design_audit；本次只验证当前程序使用契约。
    _ov = "### 3.1 表\n\n| 代理控制 | `/api/proxy/*` |\n\n### 3.2 下\n"
    _ovm = re.search(r"^### 3\.1 .*?$(.*?)(?=^### )", _ov, re.M | re.S)
    ecases += [
        ("程序对账不冒充已检查规划设计", audit()["route_group_check"] == "not_in_program_scope"),
        ("分组缺口能检出",
         _overview_group_gaps({"/api/proxy/start", "/api/snapshots"},
                              "### 3.1 表\n\n| 代理控制 | `/api/proxy/*` |\n\n### 3.2 下\n")
         == ["/api/snapshots/*（如 /api/snapshots）不在架构总览 §3.1 分组表里"]),
        ("通配写法覆盖同组全部端点",
         not _overview_group_gaps({"/api/snapshots", "/api/snapshots/export",
                                   "/api/snapshots/<id>/thinking"},
                                  "### 3.1 表\n\n| 快照 | `/api/snapshots/*` |\n\n### 3.2 下\n")),
        ("旧表样例的 §3.1 段落解析得到正文", bool(_ovm and "/api/" in _ovm.group(1))),
        ("显式核对的旧表缺失时仍检出缺口",
         _overview_group_gaps({"/api/proxy/start"}, "# 没有旧表\n")
         == ["/api/proxy/*（如 /api/proxy/start）不在架构总览 §3.1 分组表里"]),
        ("分组缺口不挡发版（软）", n_hard(uncovered_route_groups=["/api/x/* 不在表里"]) == 0),
    ]
    # spec 对账：提取器要真读到东西（读空了会让检查静默变成永远通过），
    # 两份 spec 的一致性是 260801 真事故（mac spec 没跟上 brotli）的防线。
    sf = _spec_facts()
    a, b = sf.get("build.spec", {}), sf.get("build-mac.spec", {})
    ecases += [
        ("两份 spec 都提取到 datas", bool(a.get("datas")) and bool(b.get("datas"))),
        ("spec 的 datas 源路径都存在",
         all((ROOT / d).exists() for f in sf.values() for d in f["datas"])),
        ("两份 spec 的 datas 一致", a.get("datas") == b.get("datas")),
        ("两份 spec 的显式 hiddenimports 一致", a.get("hidden") == b.get("hidden")),
        ("新界面资源在打包清单里且使用登记生成的帮助", "src/templates/v05" in a.get("datas", [])
         and "src/static/v05" in a.get("datas", [])
         and "collect_submodules(\"ccwa\")" in _read(ROOT / "tools/build/package_inputs.py")),
        ("两份 spec 都刻了版本资源", a.get("version_res") and b.get("version_res")),
        # 反向断言：掉了版本资源必须被判成硬差异。检查本身不被验证，就是下一个
        # 「守卫函数存在但调用点缺失」。
        ("spec 掉了版本资源会挡发版",
         n_hard(spec_divergence=["build-mac.spec 没有引入 tools/build/version_res.py"]) == 1),
    ]
    # CHANGELOG 格式：长正文合法，机械折行必须拦截，缺失文件必须明确报错。
    import tempfile as _tf
    _cd = pathlib.Path(_tf.mkdtemp())
    _NL = chr(10)
    _good_en = "## Unreleased" + _NL * 2 + "- Retries now merge into the turn they retry." + _NL
    _long_en = "## Unreleased" + _NL * 2 + "- Requests previously lost their original error when a later retry succeeded. The recording now preserves both attempts and explains which response belongs to each attempt, so users can investigate the initial failure without mistaking the final success for the entire interaction." + _NL
    _wrap_en = "## Unreleased" + _NL * 2 + "- A line that got" + _NL + "  hard wrapped here." + _NL
    _quote_en = "> first quoted line" + _NL + "> folded continuation" + _NL
    _long_zh = "## 未发布" + _NL * 2 + "- 之前重试成功后，界面只展示最后一次结果，用户无法理解最初为什么失败。现在保留每次请求及其对应响应，并明确展示重试关系，便于追溯原始错误及最终恢复过程。" + _NL
    _rel_en = "## v0.1.0" + _NL * 2 + "- " + "word " * 40 + _NL

    def _w(name, text):
        f = _cd / name
        f.write_text(text, encoding="utf-8")
        return [f]

    _t_long = _changelog_style(_w("a.md", _long_en))
    _t_zh = _changelog_style(_w("CHANGELOG.md", _long_zh))
    _t_wrap = _changelog_style(_w("b.md", _wrap_en))
    _t_quote = _changelog_style(_w("c.md", _quote_en))
    _t_good = _changelog_style(_w("d.md", _good_en))
    _history_wrap = _changelog_style(_w("CHANGELOG-history.md", "## v0.1.0\n\n- 历史条目被\n  机械折行。\n"))
    _structured = "\n".join([
        "## 未发布", "", "- 简短改动。", "  - 子项。", "    1. 有序子项。", "",
        "独立的自然段。", "", "第二个有意义的段落。", "", "```python",
        "# code", "print('first')", "print('second')", "```", "",
        "~~~text", "## 未发布", "- " + "字" * 60, "~~~", "",
        "    first indented code line", "    second indented code line", "",
        "| 项目 | 状态 |", "|---|---|", "| 示例 | 正常 |", "",
        "> 第一段。", ">", "> 第二段。", "", "显式换行。  ", "下一行。", ""])
    _missing_raised = False
    try:
        _changelog_style([_cd / "missing.md"])
    except SystemExit:
        _missing_raised = True
    ecases += [
        ("较长英文未发布正文允许", _t_long == []),
        ("较长中文未发布正文允许", _t_zh == []),
        ("历史文件硬折行同样检出", len(_history_wrap) == 1),
        ("代码表格嵌套列表及独立段落不误报", _changelog_style(_w("structured.md", _structured)) == []),
        ("缺失必需变更记录立即报错", _missing_raised),
        ("续行(硬折行)能检出", len(_t_wrap) == 1),
        ("被折成多行的引用块能检出", len(_t_quote) == 1),
        ("合规条目不误报", _t_good == []),
        ("较长历史正文允许", _changelog_style(_w("f.md", _rel_en)) == []),
        ("真实两份 CHANGELOG 无硬折行", _changelog_style() == []),
        ("CHANGELOG 硬折行挡验收", n_hard(changelog_hard_wrapped=["x.md:9 续行"]) == 1),
    ]
    # 三份变更记录的分层（260913）。正例用仓库真实文件；反例逐条造，因为这三条都是
    # 「放过了才致命」——漏判的后果是发版时拿上一版说明发出去，而那时已经不可回收。
    _ly = _cd / "layout"
    _ly.mkdir(exist_ok=True)

    def _lw(name, text):
        f = _ly / name
        f.write_text(text, encoding="utf-8")
        return f

    _rn_ok = _NL.join(["<!--", "tag: v0.4.37", "-->", "", "## 中文", "", "- 条目。", "",
                       "## English", "", "- Entry.", "", "## 日本語", "", "- 項目。", ""])
    _cur_ok = _lw("cur_ok.md", "## v0.4.37 - 2026-09-13" + _NL * 2 + "### 新增" + _NL * 2 + "- 条目。" + _NL)
    _hist_ok = _lw("hist_ok.md", "## v0.4.36" + _NL * 2 + "### 文档" + _NL * 2 + "- 条目。" + _NL)
    _notes_ok = _lw("rn_ok.md", _rn_ok)
    _cur_two = _lw("cur_two.md", _cur_ok.read_text(encoding="utf-8") + _NL + "## v0.4.36 - 2026-09-12" + _NL * 2 + "- 条目。" + _NL)
    _cur_lang = _lw("cur_lang.md", "## v0.4.37" + _NL * 2 + "### 中文" + _NL * 2 + "#### 新增" + _NL * 2 + "- 条目。" + _NL)
    _notes_stale = _lw("rn_stale.md", _rn_ok.replace("v0.4.37", "v0.4.36"))
    _notes_1lang = _lw("rn_1lang.md", _NL.join(["<!--", "tag: v0.4.37", "-->", "", "## 中文", "", "- 条目。", ""]))
    _notes_notag = _lw("rn_notag.md", _rn_ok.replace("tag: v0.4.37", "（忘了写 tag）"))
    ecases += [
        ("真实三份变更记录分层合规", _changelog_layout() == []),
        ("样板正例不误报", _changelog_layout(_cur_ok, _hist_ok, _notes_ok) == []),
        ("CHANGELOG.md 留了两版能检出", len(_changelog_layout(_cur_two, _hist_ok, _notes_ok)) == 1),
        ("CHANGELOG 里的语言小节能检出", len(_changelog_layout(_cur_lang, _hist_ok, _notes_ok)) == 1),
        ("RELEASE_NOTES 停在上一版能检出", len(_changelog_layout(_cur_ok, _hist_ok, _notes_stale)) == 1),
        ("RELEASE_NOTES 缺语种能检出", len(_changelog_layout(_cur_ok, _hist_ok, _notes_1lang)) == 1),
        ("RELEASE_NOTES 没写 tag 能检出", len(_changelog_layout(_cur_ok, _hist_ok, _notes_notag)) == 1),
        ("RELEASE_NOTES 缺失能检出", len(_changelog_layout(_cur_ok, _hist_ok, _ly / "nope.md")) == 1),
        ("分层不合口径挡验收", n_hard(changelog_layout=["x"]) == 1),
    ]
    # `>` 三类闸门（260904）：三个豁免各造一个正例、修辞块造一个反例。
    # 豁免写错方向（把该报的放过）与报错方向同样致命，所以正反都测。
    _bq = _cd / "bq.md"
    _bq.write_text(_NL.join([
        "> 读者：谁谁谁。**触发时机：动手之前**。", "", "## 一节", "",
        "> ⚠️ 这条是警示，必须留。", "",
        "> **自检**：改 X 必须同步 Y。", "",
        "> **一句被抬起来的洞见**——这类要降级为正文。", ""]), encoding="utf-8")
    _bq_hits = _blockquote_style([_bq])
    ecases += [
        ("修辞性引用块能检出", len(_bq_hits) == 1),
        ("首块（受众声明）豁免", not any(":1 " in h for h in _bq_hits)),
        ("emoji 警示块豁免", not any("警示" in h for h in _bq_hits)),
        ("自检钩子块豁免", not any("自检" in h for h in _bq_hits)),
        ("真实 docs/ 无修辞性引用块", not _blockquote_style()),
    ]
    for name, passed in ecases:
        print("[枚举对账]", ("PASS " if passed else "FAIL ") + name)
        ok = ok and passed
    return 0 if ok else 1


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(_selftest())
    main()
