#!/usr/bin/env python3
"""改完代码必须跑的全部检查，一条命令按顺序跑完。

    uv run python tools/checks/verify_all.py               # 全部跑，任何一条失败就停
    uv run python tools/checks/verify_all.py --keep-going  # 失败也继续，最后汇总
    uv run python tools/checks/verify_all.py --list        # 只列出会跑哪些、各查什么

本机和 CI（release.yml 的 verify job）跑的是同一个脚本。**验证清单只在这里维护**：
以前开发约定和 release.yml 各列一份，`update_selftest` 就曾经在 CI 里跑、文档里漏登。
新加自测只改下面的 STEPS；`tests/` 下有 `*_selftest.py` / `*_selftest.js` 没登记进来，
开跑前直接报错。

顺序有意：先语法、再静态对账（秒级，失败得最快），最后跑真起进程的自测。
不在这里的：需要浏览器的检查（tests/manual/、contrast_probe.js、smoke_probe.js）照旧手动跑；
官网检查 site_audit 属于官网部署，不挡软件发版。操作步骤见 docs/操作/开发与验证.md。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable

# (阶段, 命令, 查什么)
STEPS: list[tuple[str, list[str], str]] = [
    ("运行环境", [PY, "tools/checks/runtime_audit.py", "--self-test"], "Python/SQLite 版本边界的坏样例会失败"),
    ("运行环境", [PY, "tools/checks/runtime_audit.py"], "验证和双平台打包使用固定 Python 与满足门槛的 SQLite"),
    ("语法", [PY, "-m", "compileall", "-q", "src", "tests", "tools"], "全部 Python 文件能编译"),
    ("功能索引", [PY, "tools/checks/feature_index.py"], "只校验现有程序的历史编号/路径索引及归档来源标记"),
    ("文档分工", [PY, "tests/docs_workspace_selftest.py"], "独立程序和显式工作区两种输入、坏索引和断链边界"),
    ("新架构", [PY, "tools/checks/architecture_audit.py", "--self-test"], "新包反向依赖、动态定位、导入副作用等坏样例必须失败"),
    ("新架构", [PY, "tools/checks/architecture_audit.py"], "新包依赖白名单、功能编号、单一导入身份和500行限制"),
    ("合同生成", [PY, "tools/build/build_contracts.py"], "从实际登记生成并验证 JSON Schema 与 JSDoc"),
    ("合同生成", ["node", "--check", "build/contracts/api.types.js"], "生成的前端类型文件是合法 JavaScript"),
    ("说明书", [PY, "tools/build/build_docs.py"], "只编译仓库内使用说明和开发操作；不要求本机规划材料"),
    ("说明书", [PY, "tools/checks/docs_links_audit.py", "--self-test"], "生成网页链接检查可抓住改写后的断链和目录逃逸"),
    ("说明书", [PY, "tools/checks/docs_links_audit.py"], "检查生成外壳和 Markdown 渲染后的链接、图片及脚本"),
    ("静态对账", [PY, "tools/checks/design_audit.py", "--self-test"], "当前规划检查能发现缺入口、未登记正文、断链和缺标题"),

    ("静态对账", [PY, "tools/checks/doc_audit.py", "--self-test"], "文档检查自己的判据真会响"),
    ("静态对账", [PY, "tools/checks/doc_audit.py"],
     "现行操作与使用说明：完整性、登记接口/CLI、脚本路径、断链、发布及打包约束"),
    ("静态对账", [PY, "tools/checks/rules_for.py", "--self-test"], "任务入口检查的判据自测"),
    ("静态对账", [PY, "tools/checks/rules_for.py", "--check"],
     "历史功能索引与当前操作入口完整；按改动定位归档原需求及操作说明"),
    ("静态对账", [PY, "tools/checks/check_i18n_js.py"], "index.html 三语键集同步 + <script> 语法"),
    ("静态对账", [PY, "tools/checks/check_render.py"], "DAG 固定高度卡片的内容不被 overflow 裁掉（v0.4.8 同型防线）"),
    ("静态对账", [PY, "tools/checks/check_refs.py"], "index.html 的 JS 调用与 CSS 类引用都能解析（260807 两个真 bug 的防线）"),
    ("静态对账", [PY, "tools/checks/check_tokens.py", "--self-test"], "token 检查自己的判据真会响"),
    ("静态对账", [PY, "tools/checks/check_tokens.py"], "0.5 界面样式不绕开设计 token（界面规格 2.2）"),
    ("静态对账", [PY, "tools/checks/workspace_audit.py", "--self-test"], "目录检查自己的判据真会响"),
    ("静态对账", [PY, "tools/checks/workspace_audit.py"], "必需文件在、已下线路径没回来、README 链接不断、发版工作流的边界"),

    ("自测", [PY, "src/settings_guard.py", "--self-test"], "settings 守卫（含陈旧 marker 不覆盖用户配置）"),
    ("自测", [PY, "src/upstream_history.py", "--self-test"], "上游配置历史与一键还原（含自指不入历史、订阅态还原=删键）"),
    ("自测", [PY, "tests/proxy_selftest.py"], "代理 e2e"),
    ("自测", [PY, "tests/cli_selftest.py"],
     "CLI e2e（真起 daemon/patch/restore，走临时目录；「[1.5] 盲区雷达」段含工具面两档与 beta 归属的断言）"),
    ("自测", [PY, "tests/doctor_selftest.py"], "配置体检（规则命中 + 误报 + 健壮性 + 只读）"),
    ("自测", [PY, "tests/diagnose_selftest.py"], "失败聚合 + 跨天趋势（归并 / 趋势 / 新鲜度 / 有界）"),
    ("自测", [PY, "tests/snapshot_selftest.py"],
     "快照存储 / 精确对比 / 思考链抽取 / 多轮对话拼装与批量清理（预算硬约束 / 可得性判档 / 水印级差异 / "
     "定界逃逸 / 历史截断自陈）+ 归纳管线（并发按序返回 / 一批失败不连坐 / 退避与配置错立刻放弃 / "
     "一轮不拆两批 / 续跑只补缺口）+ 快照便携包往返（签名非空 / 同 sid 改名不覆盖 / 归纳与问答跟着搬）"),
    ("自测", [PY, "tests/update_selftest.py"], "就地更新（来源守卫 / 校验 / 前置门 / 替换与回滚，假传输不联网）"),
    ("自测", [PY, "tests/pack_selftest.py"], "录制压实格式（去重 / 随机访问 / 逐字节还原 / 版本门 / .ccwa 往返）"),
    ("自测", [PY, "tests/view_selftest.py"],
     "API 浏览面（不带 format=html 时逐字节不变 / 注入转义 / 流式放行 / 超限明说 / 清单不腐化 / "
     "样例 URL 拿去真跑必须 200 / 三套外观各有一份 token）"),
    ("自测", [PY, "tests/llm_selftest.py"], "LLM 输入上限配置（老配置零变化 / 截断事件带配置值 / 花钱旋钮两侧夹取；不真调 LLM）"),
    ("自测", [PY, "tests/rolling_selftest.py"],
     "滚动分片压实（切段 / 分片在前尾巴在后的顺序 / 切段前后读取逐条一致 / 压实失败还原成「就像没切过」 / "
     "断电 sealing 残留靠哈希区分并回与可删 / 合并回单 pack 后逐字节还原 / 删除覆盖分片 / 阈值走真实 append 热路径）"),
    ("自测", [PY, "tests/observe_selftest.py"],
     "外环观测状态（幂等重放不增条目 / 一批里有非法操作则整批不生效 / base_revision 冲突不静默覆盖 / "
     "改判回改原条目并留痕 / 历史与提交流水有界 / id 形状防路径穿越）"),
    ("自测", [PY, "tests/observe_trace_selftest.py"], "只读增量投影、范围隔离、工具结果归属与缓存失败恢复"),
    ("自测", [PY, "tests/observe_scope_selftest.py"], "显式首末请求范围、同泳道与 scope 约束、HTTP 重放与版本冲突"),
    ("自测", [PY, "tests/observe_goal_selftest.py"], "初始理解与目标历史冻结、显式分叉汇合、达成证据要求"),
    ("自测", [PY, "tests/actions_selftest.py"], "对话去重、原始索引续读、辅助过滤、空轮询不读历史"),
    ("自测", ["node", "tests/observe_map_selftest.js"], "三语、预测窗口、原判断与核对、缺失/空返回、转义与主题 token"),
    ("自测", ["node", "tests/observe_guide_selftest.js"],
     "「复制接入说明」三语×已建/未建观测的文本：走同一条 copyAndReport、含关键契约词、无未解析插值、URL 编码正确"),
    ("0.5 合约", [PY, "-m", "pytest", "tests/v05/unit", "tests/v05/contract", "-q",
                  "-m", "not (e2e or manual or paid or macos)"],
     "公共类型、显式组装、导入守卫和真实服务/本地合成上游；不执行平台/付费/浏览器项"),
    ("0.5 前端状态", ["node", "--test", "tests/v05/js/**/*.test.mjs"],
     "纯状态、接口合同、分页竞态、缓存和路由；布局与实际点击另用浏览器验证"),
]


def _label(cmd: list[str]) -> str:
    return " ".join("python" if c == PY else c for c in cmd)


def unregistered_selftests() -> list[str]:
    """tests/ 下存在、却没登记进 STEPS 的自测文件。"""
    registered = {c for _, cmd, _ in STEPS for c in cmd}
    found = sorted(p.relative_to(ROOT).as_posix()
                   for pat in ("*_selftest.py", "*_selftest.js")
                   for p in (ROOT / "tests").rglob(pat))
    return [f for f in found if f not in registered]


def unregistered_v05_tests() -> list[str]:
    """New suites use recursive framework collection; unknown folders fail closed."""
    errors = []
    root = ROOT / "tests/v05"
    commands = [cmd for _, cmd, _ in STEPS]
    # Node 24 does not collect an explicit directory argument. Expand the same
    # registered glob when auditing; a directory prefix alone is not coverage.
    node_files = set()
    for cmd in commands:
        if cmd[:2] != ["node", "--test"]:
            continue
        for pattern in cmd[2:]:
            if pattern.startswith("-"):
                continue
            for candidate in ROOT.glob(pattern):
                if candidate.is_file():
                    node_files.add(candidate.relative_to(ROOT).as_posix())
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(ROOT).as_posix()
        if path.suffix == ".py" and (path.name.startswith("test_") or path.stem.endswith("_test")):
            suite = path.relative_to(root).parts[0]
            if suite in {"unit", "contract"}:
                if not any("pytest" in cmd and f"tests/v05/{suite}" in cmd for cmd in commands):
                    errors.append(relative)
            else:
                errors.append(relative + "：需登记该层执行器和运行边界")
        elif path.suffix in {".js", ".mjs", ".cjs"} and (
                path.stem == "test" or path.name.startswith(("test_", "test-"))
                or path.stem.endswith((".test", "_test", "-test"))):
            if relative not in node_files:
                errors.append(relative)
    for suite in ("unit", "contract"):
        if not any(path.name.startswith("test_") or path.stem.endswith("_test")
                   for path in (root / suite).rglob("*.py")):
            errors.append(f"tests/v05/{suite}：已登记的测试层为空")
    return errors


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser(description="改完代码必须跑的全部检查")
    ap.add_argument("--list", action="store_true", help="只列出会跑哪些、各查什么")
    ap.add_argument("--keep-going", action="store_true", help="失败也继续，最后汇总")
    ap.add_argument("--planning-root", type=Path, help="另核对显式指定的规划材料并构建完整阅读站")
    ap.add_argument("--archive-root", type=Path, help="另核对历史功能索引的原需求归档，不作为新规划检查")
    args = ap.parse_args()
    steps = list(STEPS)
    if args.planning_root:
        planning = str(args.planning_root.resolve())
        steps += [
            ("工作区文档", [PY, "tools/checks/design_audit.py", "--planning-root", planning], "当前体系入口、实际正文、链接和配图"),
            ("工作区文档", [PY, "tools/checks/planning_audit.py", "--planning-root", planning], "规划正文源码路径及当前操作入口引用逐项检查"),
            ("工作区文档", [PY, "tools/build/build_docs.py", "--planning-root", planning], "合并程序与规划材料的完整阅读站"),
            ("工作区文档", [PY, "tools/checks/docs_links_audit.py", "--root", "build/workspace-docs"], "完整站渲染后的链接与资源"),
        ]
    else:
        print("检查范围：程序仓库；未读取或验证 planning 材料。")
    if args.archive_root:
        steps.append(("历史来源", [PY, "tools/checks/feature_index.py", "--archive-root", str(args.archive_root.resolve())],
                      "历史功能编号与归档原需求独立核对；不作为新规划需求"))

    if args.list:
        for i, (stage, cmd, what) in enumerate(steps, 1):
            print(f"{i:2d}. [{stage}] {_label(cmd)}\n      {what}")
        return 0

    missing = unregistered_selftests() + unregistered_v05_tests()
    if missing:
        print("verify_all: 这些自测没登记进 tools/checks/verify_all.py 的 STEPS，先登记再跑：")
        for f in missing:
            print(f"  - {f}")
        return 1

    failed: list[str] = []
    started = time.monotonic()
    for i, (stage, cmd, _) in enumerate(steps, 1):
        label = _label(cmd)
        print(f"\n===== [{i}/{len(steps)}] {stage}：{label}", flush=True)
        t = time.monotonic()
        code = subprocess.call(cmd, cwd=ROOT, env={**os.environ, "CCWA_TEST_PYTHON": sys.executable})
        took = time.monotonic() - t
        if code != 0:
            print(f"----- 失败（退出码 {code}，{took:.0f} 秒）：{label}", flush=True)
            failed.append(label)
            if not args.keep_going:
                break
        else:
            print(f"----- 通过（{took:.0f} 秒）", flush=True)

    total = time.monotonic() - started
    print()
    if failed:
        print(f"verify_all: {len(failed)} 条失败（共用时 {total:.0f} 秒）：")
        for f in failed:
            print(f"  - {f}")
        if not args.keep_going:
            print("后面的没有跑。要一次看全部结果加 --keep-going。")
        return 1
    print(f"verify_all: 全部 {len(steps)} 条通过（共用时 {total:.0f} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
