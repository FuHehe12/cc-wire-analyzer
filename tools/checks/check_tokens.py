"""0.5 界面设计 token 检查：src/static/ui/ 下的样式有没有绕开 token。

现有界面规则来源是已归档的旧规划 docs/设计/界面规格.md「2.2 设计 token 与样式结构（0.5）」的「机器检查」一段，
来由见本机 issue 260927_前端设计token与目录结构。这里只放能机械判断的；要靠判断的
（该选哪个语义、值不值得新加一个 token、三套外观下好不好看）写在规格里，不在这里硬猜。

报错（退出码 1）：
  T1 命名：基础值 --p-色系-亮度（数字与色值的 HSL 亮度一致），尺寸档和语义 token 用登记过的前缀，组件 token --c-<组件>-*
  T2 基础值只能在主题无关块里定义，而且是字面值；其他 token 不许写颜色字面值
  T3 三套外观定义的 token 名完全一样；主题无关块和主题块不重名
  T4 引用的 token 必须有定义；不许写 fallback（token 文件总会加载，fallback 只会悄悄降级）
  T5 --p-* 只许在 tokens.css 里被引用；--c-<组件>-* 只许在同名文件里被引用
  T6 组件样式里不许写死颜色、字号、字重、行高、字体、间距、圆角、阴影、层级、动效时长
  T7 媒体查询只用 @breakpoints 登记过的断点
  T8 @contrast 登记的文字与表面组合，每套外观都要达到给定对比度
提示（不挡）：还没有被组件引用的 token；所有 token-exempt 豁免。

豁免写法：同一行加 /* token-exempt: 原因 */，原因不能为空。

用法：uv run python tools/checks/check_tokens.py [--verbose] [--self-test]
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SHARED_PREFIXES = ("font-", "size-", "weight-", "leading-", "space-", "radius-", "z-", "duration-", "easing-")
THEMED_PREFIXES = ("surface-", "border-", "text-", "accent-", "focus-", "selection-", "status-", "shadow-")
PRIM_RE = re.compile(r"^p-(?:[a-z]+-\d{2,3}(?:-a\d{2})?|shadow-[a-z]+-\d)$")
COMP_RE = re.compile(r"^c-([a-z0-9]+)-[a-z0-9-]+$")
COLOR_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color-mix)\(|"
                      r"\b(?:white|black|red|green|blue|gray|grey|orange|yellow|purple|pink|silver)\b")
EXEMPT_RE = re.compile(r"/\*\s*token-exempt:\s*(\S.*?)\s*\*/")
# 组件里这些属性的值不许残留字面数值（去掉 var() 之后再看）
LEN = r"-?\d*\.?\d+(?:px|rem|em|pt|vh|vw|ch)\b"
TIME = r"\d*\.?\d+m?s\b"
BARE = r"(?<![\w.-])-?\d*\.?\d+(?![\w.%])"
PROP_RULES: list[tuple[re.Pattern, str, str]] = [
    (re.compile(r"^font-size$"), LEN, "字号"),
    (re.compile(r"^font-weight$"), BARE, "字重"),
    (re.compile(r"^line-height$"), BARE + "|" + LEN, "行高"),
    (re.compile(r"^(?:margin|padding)(?:-[a-z-]+)?$|^(?:row-|column-)?gap$|^inset(?:-[a-z-]+)?$"), LEN, "间距"),
    (re.compile(r"^border(?:-[a-z]+)*-radius$"), LEN, "圆角"),
    (re.compile(r"^box-shadow$"), LEN, "阴影"),
    (re.compile(r"^z-index$"), BARE, "层级"),
    (re.compile(r"^(?:transition|animation)(?:-duration|-delay)?$"), TIME, "动效时长"),
]


def strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S)


def blocks(css: str) -> list[tuple[str, str, int]]:
    """展平成 (选择器, 块内文本, 起始行)，@media 里的块选择器前面带上 @media 条件。"""
    clean = strip_comments(css)
    out, stack, start, sel_start = [], [], 0, 0
    for i, ch in enumerate(clean):
        if ch == "{":
            stack.append((clean[sel_start:i].strip(), i + 1))
            sel_start = i + 1
        elif ch == "}":
            if not stack:
                continue
            sel, body_start = stack.pop()
            body = clean[body_start:i]
            if "{" not in body:
                prefix = " ".join(s for s, _ in stack)
                out.append(((prefix + " " + sel).strip(), body, clean.count("\n", 0, body_start) + 1))
            sel_start = i + 1
    return out


def decls(body: str) -> list[tuple[str, str]]:
    return [(m.group(1).strip(), m.group(2).strip()) for m in re.finditer(r"([\w-]+)\s*:\s*([^;]+)", body)]


def read_tokens(path: Path) -> dict:
    css = path.read_text(encoding="utf-8")
    shared: dict[str, str] = {}
    themes: dict[str, dict[str, str]] = {}
    media_overrides: set[str] = set()
    errors: list[str] = []
    for sel, body, line in blocks(css):
        d = {k[2:]: v for k, v in decls(body) if k.startswith("--")}
        if sel == ":root":
            for k in d.keys() & shared.keys():
                errors.append(f"T3 tokens.css:{line} 主题无关块重复定义 --{k}")
            shared.update(d)
        elif sel.startswith("@media") and sel.endswith(":root"):
            media_overrides |= d.keys()
        elif "data-theme" in sel:
            names = sorted(set(re.findall(r'data-theme="(\w+)"', sel)))
            for n in names:
                themes.setdefault(n, {}).update(d)
        else:
            errors.append(f"T2 tokens.css:{line} token 文件里只放 :root 和主题块，出现了 {sel}")
    bp = re.search(r"@breakpoints:\s*([^*]+)\*/", css)
    contrast = [(float(m.group(1)), m.group(2).split(), m.group(3).split())
                for m in re.finditer(r"@contrast\s+([\d.]+):\s*(.*?)\s+on\s+(.*?)\s*\*/", css)]
    return {"shared": shared, "themes": themes, "media": media_overrides, "errors": errors,
            "breakpoints": set(re.findall(r"\d+px", bp.group(1))) if bp else set(), "contrast": contrast}


def _no_var(v: str) -> str:
    """去掉 var(...)：token 名里的 green、white 不是颜色字面值。"""
    return re.sub(r"var\([^()]*\)", "", v)


def check_definitions(tk: dict) -> list[str]:
    errs = list(tk["errors"])
    shared, themes = tk["shared"], tk["themes"]
    for k, v in shared.items():
        if k.startswith("p-"):
            if not PRIM_RE.match(k):
                errs.append(f"T1 基础值 --{k} 不符合 --p-色系-亮度[-aNN] 或 --p-shadow-色系-档")
            if "var(" in v:
                errs.append(f"T2 基础值 --{k} 必须是字面值，不能再引用别的 token")
            m = re.fullmatch(r"p-[a-z]+-(\d+)", k)
            rgb = _hex(v)
            if m and rgb:
                light = int((max(rgb) + min(rgb)) / 2 * 100)
                if not light <= int(m.group(1)) <= light + 3:
                    errs.append(f"T1 基础值 --{k} 的亮度实际是 {light}，名字里的数字要等于它（撞号最多加 3）")
        elif COMP_RE.match(k):
            if COLOR_RE.search(_no_var(v)):
                errs.append(f"T2 组件 token --{k} 写了颜色字面值，颜色要先进基础色板")
        elif not k.startswith(SHARED_PREFIXES):
            errs.append(f"T1 主题无关块里的 --{k} 没用登记过的前缀 {SHARED_PREFIXES}")
        elif COLOR_RE.search(_no_var(v)) and not k.startswith("font-"):
            errs.append(f"T2 --{k} 写了颜色字面值")
    for k in tk["media"] - shared.keys():
        errs.append(f"T3 @media 里覆盖了主题无关块没有的 --{k}")
    if not themes:
        errs.append("T3 tokens.css 里没有主题块")
    all_names = set().union(*themes.values()) if themes else set()
    for name, d in themes.items():
        for k in sorted(all_names - d.keys()):
            errs.append(f"T3 外观 {name} 缺 --{k}（这套外观会悄悄用不上它）")
        for k, v in d.items():
            if k in shared:
                errs.append(f"T3 --{k} 同时在主题无关块和外观 {name} 里定义")
            if k.startswith("p-"):
                errs.append(f"T2 基础值 --{k} 不许在外观 {name} 里定义")
            elif not (k.startswith(THEMED_PREFIXES) or COMP_RE.match(k)):
                errs.append(f"T1 外观 {name} 里的 --{k} 没用登记过的前缀 {THEMED_PREFIXES}")
            if COLOR_RE.search(_no_var(v)):
                errs.append(f"T2 外观 {name} 的 --{k} 写了颜色字面值，要指向基础色板")
    return errs


def refs_in(text: str, is_js: bool) -> list[tuple[str, bool, int]]:
    """(token 名, 是否带 fallback, 行号)。JS 里只认引号中的 --name。"""
    out = []
    if is_js:
        for m in re.finditer(r"""['"`]--([a-z][\w-]*)['"`]""", text):
            out.append((m.group(1), False, text.count("\n", 0, m.start()) + 1))
    else:
        clean = strip_comments(text)
        for m in re.finditer(r"var\(\s*--([\w-]+)\s*(,)?", clean):
            out.append((m.group(1), bool(m.group(2)), clean.count("\n", 0, m.start()) + 1))
    return out


def check_usage(ui: Path, tk: dict) -> tuple[list[str], set[str], list[str]]:
    errs, used, exempts = [], set(), []
    defined = set(tk["shared"]).union(*tk["themes"].values()) if tk["themes"] else set(tk["shared"])
    tokens_file = ui / "tokens.css"
    files = sorted(p for p in ui.rglob("*") if p.suffix in (".css", ".js"))
    for f in files:
        rel = f.relative_to(ui).as_posix()
        text = f.read_text(encoding="utf-8")
        for name, fb, line in refs_in(text, f.suffix == ".js"):
            if f != tokens_file:
                used.add(name)
            if name not in defined:
                errs.append(f"T4 {rel}:{line} 引用的 --{name} 没有定义")
            if fb:
                errs.append(f"T4 {rel}:{line} var(--{name}, …) 不许写 fallback")
            if f == tokens_file:
                continue
            if name.startswith("p-"):
                errs.append(f"T5 {rel}:{line} 组件直接引用了基础值 --{name}，改用语义 token")
            m = COMP_RE.match(name)
            if m and f.stem != m.group(1):
                errs.append(f"T5 {rel}:{line} --{name} 是组件 {m.group(1)} 的 token，只能在同名文件里用")
        if f == tokens_file or f.suffix != ".css":
            continue
        for sel, body, _ in blocks(text):
            for w in re.findall(r"(\d+)px", sel) if sel.startswith("@media") else []:
                if f"{w}px" not in tk["breakpoints"]:
                    errs.append(f"T7 {rel} 媒体查询用了 {w}px，登记过的断点是 {sorted(tk['breakpoints'])}")
        for n, raw in enumerate(text.splitlines(), 1):
            ex = EXEMPT_RE.search(raw)
            if ex:
                exempts.append(f"{rel}:{n} {ex.group(1)}")
                continue
            if "token-exempt" in raw:
                errs.append(f"T6 {rel}:{n} token-exempt 后面要写原因")
            line = strip_comments(raw)
            for prop, value in decls(line):
                if prop.startswith("--"):
                    continue
                rest = _no_var(value)
                if COLOR_RE.search(rest):
                    errs.append(f"T6 {rel}:{n} {prop} 写死了颜色：{value}")
                    continue
                for pat, lit, what in PROP_RULES:
                    if pat.match(prop) and re.search(lit, re.sub(r"\b0\b", "", rest)):
                        errs.append(f"T6 {rel}:{n} {prop} 写死了{what}：{value}")
                if prop == "font-family" and rest.strip():
                    errs.append(f"T6 {rel}:{n} font-family 要用 --font-ui 或 --font-mono")
    return errs, used, exempts


def _hex(v: str) -> tuple[float, float, float] | None:
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", v.strip())
    return tuple(int(m.group(1)[i:i + 2], 16) / 255 for i in (0, 2, 4)) if m else None


def _lum(rgb) -> float:
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def resolve(name: str, theme: dict, shared: dict, depth: int = 0) -> str | None:
    v = theme.get(name, shared.get(name))
    if v is None or depth > 10:
        return None
    m = re.fullmatch(r"var\(--([\w-]+)\)", v.strip())
    return resolve(m.group(1), theme, shared, depth + 1) if m else v


def check_contrast(tk: dict) -> list[str]:
    errs = []
    for need, fgs, bgs in tk["contrast"]:
        for theme, d in sorted(tk["themes"].items()):
            for fg in fgs:
                for bg in bgs:
                    a = _hex(resolve(fg.lstrip("-"), d, tk["shared"]) or "")
                    b = _hex(resolve(bg.lstrip("-"), d, tk["shared"]) or "")
                    if a is None or b is None:
                        errs.append(f"T8 外观 {theme}：{fg} on {bg} 解析不到不透明的 #RRGGBB，算不了对比度")
                        continue
                    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
                    ratio = (la + 0.05) / (lb + 0.05)
                    if ratio < need:
                        errs.append(f"T8 外观 {theme}：{fg} on {bg} 对比度 {ratio:.2f}，要求 ≥ {need}")
    return errs


def run(ui: Path, verbose: bool = False, quiet: bool = False) -> list[str]:
    tokens = ui / "tokens.css"
    if not tokens.exists():
        return [f"T0 找不到 {tokens}"]
    tk = read_tokens(tokens)
    errs = check_definitions(tk)
    use_errs, used, exempts = check_usage(ui, tk)
    errs += use_errs + check_contrast(tk)
    if quiet:
        return errs
    defined = set(tk["shared"]).union(*tk["themes"].values())
    unused = sorted(k for k in defined - used if not k.startswith("p-"))
    theme_refs = {r for d in [tk["shared"], *tk["themes"].values()] for v in d.values()
                  for r in re.findall(r"var\(--([\w-]+)\)", v)}
    dead_prims = sorted(k for k in tk["shared"] if k.startswith("p-") and k not in theme_refs)
    for e in errs:
        print("  ✗", e)
    print(f"提示：{len(unused)} 个 token 还没有组件引用" + ("" if verbose else "（--verbose 列出）"))
    if verbose:
        for k in unused:
            print("    --" + k)
    print(f"提示：{len(dead_prims)} 个基础色没被任何 token 用到" + ("：" + "、".join("--" + k for k in dead_prims) if dead_prims else ""))
    print(f"提示：{len(exempts)} 处 token-exempt 豁免")
    for x in exempts:
        print("    " + x)
    return errs


GOOD_TOKENS = """:root{
  --p-ink-10:#1A1A1A; --p-ink-100:#FFFFFF; --p-shadow-ink-1:0 1px 2px rgba(0,0,0,.4);
  --space-2:4px; --size-md:12px; --radius-md:8px; --z-modal:1000; --duration-fast:.12s;
  --font-ui:"Inter",sans-serif; --weight-strong:600; --leading-normal:1.5;
  --c-card-width:260px;
  /* @breakpoints: 760px */
}
/* @contrast 4.5: --text-default on --surface-card */
html:not([data-theme]),html[data-theme="dark"]{--surface-card:var(--p-ink-10);--text-default:var(--p-ink-100);--shadow-raised:var(--p-shadow-ink-1)}
html[data-theme="light"]{--surface-card:var(--p-ink-100);--text-default:var(--p-ink-10);--shadow-raised:var(--p-shadow-ink-1)}
"""
GOOD_COMPONENT = """.card{
  padding:var(--space-2) 0;
  font-size:var(--size-md); font-weight:var(--weight-strong); line-height:var(--leading-normal);
  font-family:var(--font-ui); width:var(--c-card-width);
  color:var(--text-default); background:var(--surface-card); border-radius:var(--radius-md);
  box-shadow:var(--shadow-raised); z-index:var(--z-modal);
  transition:opacity var(--duration-fast) ease; margin:0 auto;
  border:1px solid transparent; width:100%;
}
.legacy{width:13px; border-top:2px solid #ff0000 /* token-exempt: 测试用的豁免 */}
@media (max-width:760px){.card{padding:var(--space-2)}}
"""
BAD = [  # (改哪个文件, 内容, 应该出现的规则编号)
    ("card.css", ".card{color:#fff}", "T6"),
    ("card.css", ".card{font-size:11.5px}", "T6"),
    ("card.css", ".card{padding:6px 10px}", "T6"),
    ("card.css", ".card{z-index:9999}", "T6"),
    ("card.css", ".card{transition:all .16s ease}", "T6"),
    ("card.css", ".card{font-family:Arial}", "T6"),
    ("card.css", ".card{color:red /* token-exempt: */}", "T6"),
    ("card.css", ".card{color:var(--text-dim)}", "T4"),
    ("card.css", ".card{color:var(--text-default, #000)}", "T4"),
    ("card.css", ".card{color:var(--p-ink-10)}", "T5"),
    ("other.css", ".x{width:var(--c-card-width)}", "T5"),
    ("card.css", "@media (max-width:900px){.card{color:var(--text-default)}}", "T7"),
    ("tokens.css", GOOD_TOKENS.replace('html[data-theme="light"]{--surface-card:var(--p-ink-100);', 'html[data-theme="light"]{'), "T3"),
    ("tokens.css", GOOD_TOKENS.replace("--text-default:var(--p-ink-10)", "--text-default:var(--p-ink-100)"), "T8"),
    ("tokens.css", GOOD_TOKENS.replace("--surface-card:var(--p-ink-10)", "--surface-card:#1A1A1A"), "T2"),
    ("tokens.css", GOOD_TOKENS.replace("--space-2:4px", "--gap-2:4px"), "T1"),
    ("tokens.css", GOOD_TOKENS.replace("--p-ink-10:#1A1A1A", "--p-ink-10:#5C564C"), "T1"),
    ("tokens.css", GOOD_TOKENS.replace("--p-ink-10:#1A1A1A", "--p-ink-10:var(--p-ink-100)"), "T2"),
]


def self_test() -> int:
    failed = 0
    with tempfile.TemporaryDirectory(prefix="ccwa_tokens_") as d:
        ui = Path(d)

        def reset():
            (ui / "tokens.css").write_text(GOOD_TOKENS, encoding="utf-8")
            (ui / "card.css").write_text(GOOD_COMPONENT, encoding="utf-8")
            (ui / "other.css").write_text("", encoding="utf-8")

        reset()
        errs = run(ui, quiet=True)
        ok = not errs
        failed += not ok
        print(("PASS" if ok else "FAIL") + " 合规样例不报错" + ("" if ok else f"：{errs}"))
        for fname, content, code in BAD:
            reset()
            (ui / fname).write_text(content, encoding="utf-8")
            errs = run(ui, quiet=True)
            ok = any(e.startswith(code) for e in errs)
            failed += not ok
            print(("PASS" if ok else "FAIL") + f" {code} 会响：{fname} ← {content[:60]!r}" + ("" if ok else f"，实际 {errs}"))
    print("check_tokens 自测：" + ("全部通过" if not failed else f"{failed} 项没通过"))
    return 1 if failed else 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if "--self-test" in sys.argv:
        return self_test()
    ui = ROOT / "src" / "static" / "ui"
    errs = run(ui, verbose="--verbose" in sys.argv)
    print("check_tokens：" + ("通过" if not errs else f"{len(errs)} 处不合规"))
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
