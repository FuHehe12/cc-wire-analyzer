#!/usr/bin/env python3
"""按改动的文件，列出台账里管这些文件的需求条目和开发约定里的规矩；顺带核对每条规矩的写法。

    uv run python tools/checks/rules_for.py                 # 按还没提交的改动（含未登记的新文件）列
    uv run python tools/checks/rules_for.py src/launch/x.py # 按指定文件列
    uv run python tools/checks/rules_for.py --check         # 核对写法，再按还没提交的改动列
    uv run python tools/checks/rules_for.py --self-test     # 验证解析和匹配真会响

为什么有它：开发约定拆成了十来篇，AI 一次改动通常只碰到其中一两条规矩，读全文要么不读、
要么被淹没。每条规矩写明「管哪些代码」，这个脚本按改动文件把它们挑出来。
需求（包括安全底线）写在台账里，开发约定只写写代码的坑，所以同时按台账条目「占用」一项
列出这次碰到的条目：AI 改代码时先看到要做成什么样，再看到别踩哪些坑。

规矩的格式见开发约定「每条规矩的写法」：docs/3-development/ 下每篇的每个 `## ` 小节是一条规矩，
开头四项 `- **规矩**：`、`- **防什么**：`、`- **管哪些代码**：`、`- **怎么检查**：`。
「管哪些代码」里反引号括起的是路径，按前缀匹配（`src/proxy` 同时管 `src/proxy.py` 和 `src/proxy/`）；
形如 REC-01 的是功能编号，经台账条目「占用」一项里的路径换算成代码路径；「全部改动」表示任何改动都适用，
列表时只在末尾提一句，不逐条展开。

`--check` 是硬检查（进 verify_all）：四项齐全、功能编号在台账里存在、每条至少写了一个路径或编号。
列表本身只是提示，退出码恒为 0。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULES_DIR = ROOT / "docs" / "3-development"
LEDGER_DIR = ROOT / "docs" / "功能"
ENTRY = "开发约定.md"
FIELDS = ("规矩", "防什么", "管哪些代码", "怎么检查")
EVERYTHING = "全部改动"

_ID = re.compile(r"\b[A-Z]{2,4}-\d{2}\b")
_TICK = re.compile(r"`([^`]+)`")


def _field(block: str, name: str) -> str | None:
    m = re.search(rf"^- \*\*{name}\*\*：(.*)$", block, re.M)
    return m.group(1).strip() if m else None


def parse_rules(docs: dict[str, str]) -> list[dict]:
    """docs: {文件名: 正文}。每个 `## ` 小节一条规矩。入口篇不含规矩，不解析。"""
    rules = []
    for name, text in docs.items():
        if name == ENTRY:
            continue
        for m in re.finditer(r"^## (.+?)\n(.*?)(?=^## |\Z)", text, re.M | re.S):
            title, block = m.group(1).strip(), m.group(2)
            fields = {f: _field(block, f) for f in FIELDS}
            scope = fields["管哪些代码"] or ""
            rules.append({
                "doc": name, "title": title, "fields": fields,
                "paths": [p.strip() for p in _TICK.findall(scope)],
                "ids": _ID.findall(_TICK.sub("", scope)),
                "everything": EVERYTHING in scope,
            })
    return rules


def ledger_entries(ledger: dict[str, str]) -> dict[str, dict]:
    """台账条目编号 → {doc, title, paths}。paths 取「占用」一项里反引号括起的路径
    （没实现的写「计划放在 `src/x/`」，照样算）。"""
    out = {}
    for name, text in ledger.items():
        for m in re.finditer(r"^## ([A-Z]{2,4}-\d{2})[ \t]*(.*?)\n(.*?)(?=^## |\Z)", text, re.M | re.S):
            occ = _field(m.group(3), "占用") or ""
            out[m.group(1)] = {"doc": name, "title": m.group(2).strip(),
                               "paths": [p for p in _TICK.findall(occ) if "/" in p or p.endswith(".py")]}
    return out


def ledger_paths(ledger: dict[str, str]) -> dict[str, list[str]]:
    """台账条目编号 → 「占用」里的路径。"""
    return {k: v["paths"] for k, v in ledger_entries(ledger).items()}


def ledger_hits(entries: dict[str, dict], files: list[str]) -> list[tuple[str, dict, list[str]]]:
    out = []
    for i, e in entries.items():
        hit = [f for f in files if any(_norm(f).startswith(_norm(p)) for p in e["paths"] if _norm(p))]
        if hit:
            out.append((i, e, hit))
    return out


def _norm(p: str) -> str:
    return p.replace("\\", "/").lstrip("./")


def matches(rule: dict, files: list[str], id_paths: dict[str, list[str]]) -> list[str]:
    prefixes = [_norm(p) for p in rule["paths"]]
    for i in rule["ids"]:
        prefixes += [_norm(p) for p in id_paths.get(i, [])]
    return [f for f in files if any(_norm(f).startswith(p) for p in prefixes if p)]


def check(rules: list[dict], id_paths: dict[str, list[str]]) -> list[str]:
    errs = []
    for r in rules:
        where = f"{r['doc']}「{r['title']}」"
        for f in FIELDS:
            if not r["fields"][f]:
                errs.append(f"{where} 缺「{f}」")
        if r["fields"]["管哪些代码"] and not (r["paths"] or r["ids"] or r["everything"]):
            errs.append(f"{where}「管哪些代码」里既没有路径，也没有功能编号，也不是「{EVERYTHING}」")
        for i in r["ids"]:
            if i not in id_paths:
                errs.append(f"{where} 写的功能编号 {i} 在台账里没有")
    titles = {}
    for r in rules:
        titles.setdefault(r["title"], []).append(r["doc"])
    for t, docs in titles.items():
        if len(docs) > 1:
            errs.append(f"小节标题「{t}」在 {'、'.join(docs)} 里重名，按标题引用时会指不清")
    return errs


def changed_files() -> list[str]:
    def git(*a):
        r = subprocess.run(["git", "-c", "core.quotepath=false", *a], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        return [l for l in r.stdout.splitlines() if l.strip()] if r.returncode == 0 else []
    files = git("diff", "--name-only", "HEAD") + git("ls-files", "--others", "--exclude-standard")
    return sorted(set(files))


def _read_dir(d: Path) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(d.glob("*.md"))}


def report(rules, files, id_paths, entries=None) -> str:
    if not files:
        return "没有改动的文件，不用列规矩。"
    req = []
    for i, e, hit in ledger_hits(entries or {}, files):
        req.append(f"- {i} {e['title']}（《{e['doc'][:-3]}》）"
                   f"\n    因为改了 {', '.join(hit[:3])}{' 等' if len(hit) > 3 else ''}")
    lines, hit_everything = [], False
    for r in rules:
        if r["everything"]:
            hit_everything = True
            continue
        hit = matches(r, files, id_paths)
        if hit:
            lines.append(f"- 《{r['doc'][:-3]}》「{r['title']}」：{r['fields']['规矩'] or ''}"
                         f"\n    因为改了 {', '.join(hit[:3])}{' 等' if len(hit) > 3 else ''}")
    head = (f"这次改动（{len(files)} 个文件）碰到的需求（台账条目，在 docs/功能/）：\n"
            + ("\n".join(req) if req else "- 没有条目的「占用」写到这些文件。")
            + "\n\n碰到的开发规矩：")
    body = "\n".join(lines) if lines else "- 没有专门管这些文件的规矩。"
    tail = ("\n另外任何改动都要守的，见开发约定入口的「反复犯过的错（改代码时对照）」"
            "和标着「全部改动」的几条（验证、改动流程、章节引用）。") if hit_everything else ""
    return f"{head}\n{body}{tail}"


def self_test() -> bool:
    docs = {
        ENTRY: "## 这一节不是规矩\n随便写\n",
        "甲.md": ("## 好规矩\n- **规矩**：做 A\n- **防什么**：出 B\n- **管哪些代码**：`src/launch/`、CON-01\n"
                 "- **怎么检查**：自测\n\n## 全局规矩\n- **规矩**：跑检查\n- **防什么**：漏\n"
                 "- **管哪些代码**：全部改动\n- **怎么检查**：脚本\n"),
        "乙.md": ("## 缺项规矩\n- **规矩**：做 C\n- **管哪些代码**：`src/proxy`\n- **怎么检查**：无\n\n"
                 "## 编号不存在\n- **规矩**：x\n- **防什么**：y\n- **管哪些代码**：ZZZ-99\n- **怎么检查**：z\n\n"
                 "## 好规矩\n- **规矩**：重名\n- **防什么**：y\n- **管哪些代码**：`tests/`\n- **怎么检查**：z\n"),
    }
    ledger = {"a.md": "## CON-01 一键启动\n- **占用**：未实现（计划放在 `src/launch/`）\n\n"
                      "## REC-01 录制\n- **占用**：`src/store/`、界面列表页\n",
              "整体要求.md": "## NFR-05 不改用户配置\n- **占用**：`src/settings_guard.py`；计划放在 `src/launch/`\n"}
    rules = parse_rules(docs)
    idp = ledger_paths(ledger)
    ents = ledger_entries(ledger)
    errs = check(rules, idp)
    rep = report(rules, ["src/launch/cc.py"], idp, ents)
    by = {(r["doc"], r["title"]): r for r in rules}
    cases = [
        ("入口篇不当规矩解析", all(r["doc"] != ENTRY for r in rules)),
        ("每个二级小节解析成一条", len(rules) == 5),
        ("路径和编号分开取", by[("甲.md", "好规矩")]["paths"] == ["src/launch/"]
         and by[("甲.md", "好规矩")]["ids"] == ["CON-01"]),
        ("台账占用换算出路径", idp.get("CON-01") == ["src/launch/"] and idp.get("REC-01") == ["src/store/"]),
        ("按路径前缀命中", matches(by[("乙.md", "缺项规矩")], ["src/proxy.py", "src/proxy/a.py", "src/app.py"], idp)
         == ["src/proxy.py", "src/proxy/a.py"]),
        ("按功能编号经台账命中", matches({"paths": [], "ids": ["REC-01"]}, ["src/store/day.py"], idp)
         == ["src/store/day.py"]),
        ("反斜杠路径也能命中", matches(by[("甲.md", "好规矩")], ["src\\launch\\cc.py"], idp) == ["src\\launch\\cc.py"]),
        ("缺项能检出", any("缺项规矩" in e and "防什么" in e for e in errs)),
        ("不存在的编号能检出", any("ZZZ-99" in e for e in errs)),
        ("重名标题能检出", any("重名" in e for e in errs)),
        ("好规矩不误报", not any("甲.md「好规矩」" in e for e in errs)),
        ("全部改动不逐条列出", "跑检查" not in rep and "全部改动" in rep),
        ("台账条目带标题和所在篇", ents["NFR-05"]["title"] == "不改用户配置" and ents["NFR-05"]["doc"] == "整体要求.md"),
        ("按占用列出碰到的台账条目", "CON-01 一键启动" in rep and "NFR-05 不改用户配置" in rep
         and "REC-01" not in rep),
    ]
    real = parse_rules(_read_dir(RULES_DIR))
    real_ents = ledger_entries(_read_dir(LEDGER_DIR))
    real_errs = check(real, {k: v["paths"] for k, v in real_ents.items()})
    cases += [
        ("真实开发约定解析得到规矩", len(real) >= 20),
        ("真实开发约定写法零错误", real_errs == []),
        ("真实台账读得到整体要求", any(k.startswith("NFR-") for k in real_ents)),
    ]
    ok = True
    for name, passed in cases:
        print("[开发规矩]", ("PASS " if passed else "FAIL ") + name)
        ok = ok and passed
    for e in real_errs:
        print("   -", e)
    return ok


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="*", help="要查的文件；不给就用还没提交的改动")
    ap.add_argument("--check", action="store_true", help="核对规矩写法（硬），再列出相关规矩")
    ap.add_argument("--self-test", action="store_true", help="验证解析和匹配真会响")
    a = ap.parse_args()
    if a.self_test:
        return 0 if self_test() else 1
    rules = parse_rules(_read_dir(RULES_DIR))
    entries = ledger_entries(_read_dir(LEDGER_DIR))
    id_paths = {k: v["paths"] for k, v in entries.items()}
    if a.check:
        errs = check(rules, id_paths)
        if errs:
            print(f"开发规矩写法有 {len(errs)} 处问题（格式见开发约定「每条规矩的写法」）：")
            print("\n".join(f"- {e}" for e in errs))
            return 1
        print(f"开发规矩写法核对通过：{len(rules)} 条，四项齐全，功能编号都在台账里。")
    print(report(rules, a.files or changed_files(), id_paths, entries))
    return 0


if __name__ == "__main__":
    sys.exit(main())
