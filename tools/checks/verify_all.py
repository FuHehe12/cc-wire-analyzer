#!/usr/bin/env python3
"""阶段交付、发布和公共改动的完整检查，日常按需选单项。

    uv run python tools/checks/verify_all.py               # 全部跑，任何一条失败就停
    uv run python tools/checks/verify_all.py --keep-going  # 失败也继续，最后汇总
    uv run python tools/checks/verify_all.py --list        # 只列出会跑哪些、各查什么

本机和 CI（release.yml 的 verify job）跑的是同一个脚本。**验证清单只在这里维护**：
新加自测只改下面的 STEPS；`tests/` 下有 `*_selftest.py` / `*_selftest.js` 没登记进来，
开跑前直接报错。

顺序有意：先语法、再静态对账（秒级，失败得最快），最后跑真起进程的自测。
不在这里的：需要浏览器的检查（tests/manual/ 等）照旧手动跑。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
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
    ("程序文档", [PY, "tools/build/build_docs.py"], "生成仓库内的使用说明和开发文档，无需本机规划材料"),
    ("程序文档", [PY, "tools/checks/docs_links_audit.py", "--self-test"], "生成网页链接检查可抓住改写后的断链和目录逃逸"),
    ("程序文档", [PY, "tools/checks/docs_links_audit.py"], "检查生成外壳和 Markdown 渲染后的链接、图片及脚本"),
    ("静态对账", [PY, "tools/checks/design_audit.py", "--self-test"], "当前规划检查能发现缺入口、未登记正文、断链和缺标题"),

    ("静态对账", [PY, "tools/checks/doc_audit.py", "--self-test"], "文档检查自己的判据真会响"),
    ("静态对账", [PY, "tools/checks/doc_audit.py"],
     "现行操作与使用说明：完整性、登记接口/CLI、脚本路径、断链、发布及打包约束"),
    ("静态对账", [PY, "tools/checks/rules_for.py", "--self-test"], "任务入口检查的判据自测"),
    ("静态对账", [PY, "tools/checks/rules_for.py", "--check"],
     "历史功能索引与当前操作入口完整；按改动定位归档原需求及操作说明"),
    ("静态对账", [PY, "tools/checks/workspace_audit.py", "--self-test"], "目录检查自己的判据真会响"),
    ("静态对账", [PY, "tools/checks/workspace_audit.py"], "必需文件在、已下线路径没回来、README 链接不断、发版工作流的边界"),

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


def report_counts(report: Path) -> tuple[int, int]:
    """Count real tests, excluding Node's synthetic success for an empty file."""
    passed = skipped = 0
    for case in ET.parse(report).iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            raise ValueError("测试报告含失败项")
        if case.find("skipped") is not None:
            skipped += 1
        elif case.get("classname") == "test" and case.get("file") and (
            ROOT / case.get("name", "") == Path(case.get("file"))
        ):
            raise ValueError(f"测试文件没有用例：{case.get('name')}")
        else:
            passed += 1
    return passed, skipped


def _split_pytest_targets(args: list[str]) -> tuple[list[str], list[str]]:
    """Split pytest args into collected test files and remaining CLI flags."""
    value_flags = {"-m", "-k", "-o", "-c", "--rootdir", "--junitxml", "-W", "--tb", "--maxfail"}
    targets: list[str] = []
    flags: list[str] = []
    idx = 0
    while idx < len(args):
        token = args[idx]
        if token in value_flags and idx + 1 < len(args):
            flags.extend(args[idx:idx + 2])
            idx += 2
            continue
        if token.startswith("-"):
            flags.append(token)
            idx += 1
            continue
        candidate = ROOT / token
        if candidate.is_dir():
            for path in sorted(candidate.rglob("*.py")):
                if path.name.startswith("test_") or path.stem.endswith("_test"):
                    targets.append(path.relative_to(ROOT).as_posix())
        elif candidate.is_file():
            targets.append(candidate.relative_to(ROOT).as_posix())
        else:
            flags.append(token)
        idx += 1
    return targets, flags


def _parse_shard(spec: str | None) -> tuple[int, int] | None:
    if not spec:
        return None
    parts = spec.split("/")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ValueError(f"非法 --shard 格式（应为 K/N，例如 1/4）：{spec!r}")
    index, total = int(parts[0]), int(parts[1])
    if total < 1 or not (1 <= index <= total):
        raise ValueError(f"非法 --shard 范围：{spec!r}")
    return index, total


# Windows 单进程计时结合 CI 慢段估算的相对权重。新文件按合约 3、单元 1 分配。
# 使用固定的仓库路径，让独立检出的机器不受换行、文件大小和本地历史影响。
_SHARD_WEIGHTS = {
    "contract/test_control_session.py": 80, "contract/test_runtime_process.py": 70,
    "contract/test_models_http.py": 45, "contract/test_clients_http.py": 40,
    "contract/test_trial_reading.py": 30, "contract/test_capture_http.py": 25,
    "contract/test_question_budgets_http.py": 25, "contract/test_startup_isolation.py": 20,
    "contract/test_update_http.py": 20, "contract/test_analysis_http.py": 15,
    "contract/test_interrupted_http.py": 15, "contract/test_query_http.py": 15,
    "contract/test_system_http.py": 15, "contract/test_html_http.py": 10,
    "contract/test_threads_http.py": 10,
    "unit/test_review_scale.py": 165, "unit/test_thread_scopes.py": 110,
    "unit/test_analysis_queries.py": 45, "unit/test_thread_bundle.py": 45,
    "unit/test_comparison_cache_version.py": 35, "unit/test_cache_jobs.py": 30,
    "unit/test_analysis_resume.py": 20, "unit/test_timeline_indexed.py": 20,
    "unit/test_contract_generator.py": 15, "unit/test_thread_queries.py": 15,
    "unit/test_delete_pending_capture.py": 10, "unit/test_discovery.py": 10,
    "unit/test_help_review.py": 10, "unit/test_session_counts.py": 10,
    "unit/test_store_bundle.py": 10, "unit/test_streamed_part_budgets.py": 10,
    "unit/test_thread_history.py": 10, "unit/test_timeline_publication.py": 10,
    "unit/test_timeline_store.py": 10, "unit/test_user_config_permissions.py": 10,
    "unit/test_discovery_boundaries.py": 5, "unit/test_models.py": 5,
    "unit/test_response_tool_groups.py": 5, "unit/test_retention_policy.py": 5,
    "unit/test_timeline_incremental.py": 5, "unit/test_timeline_io.py": 5,
    "unit/test_timeline_jobs.py": 5,
}


def _select_shard_files(files: list[str], shard: tuple[int, int] | None) -> list[str]:
    if not shard or shard[1] == 1:
        return files
    index, total = shard
    # 先分配会启动服务的合约测试，再用单元测试补齐。每类从最耗时的文件开始。
    jobs = []
    for path in files:
        key = path.removeprefix("tests/v05/")
        contract = key.startswith("contract/")
        weight = _SHARD_WEIGHTS.get(key, 3 if contract else 1)
        jobs.append((not contract, -weight, path))

    loads = [0] * min(total, len(files))
    selected = []
    for _, negative_weight, path in sorted(jobs):
        lightest = min(range(len(loads)), key=loads.__getitem__)
        loads[lightest] -= negative_weight
        if lightest + 1 == index:
            selected.append(path)
    return selected


def _run_pytest_sharded(
    cmd: list[str], env: dict[str, str], folder: Path, workers: int, shard: tuple[int, int] | None = None,
) -> tuple[int, int]:
    all_files, flags = _split_pytest_targets(cmd[3:])
    files = _select_shard_files(all_files, shard)
    if shard:
        if not files:
            raise ValueError(f"分片 {shard[0]}/{shard[1]} 未分配到测试文件")
        print(f"分片 {shard[0]}/{shard[1]}：执行 {len(files)}/{len(all_files)} 个测试文件（单进程隔离）...", flush=True)
    if workers <= 1 or len(files) < workers * 2:
        report = folder / "tests.xml"
        targets = [PY, "-m", "pytest", *files, *flags, "--durations=10"] if shard else cmd
        run_cmd = [*targets, "-rs", f"--junitxml={report}"]
        code = subprocess.call(run_cmd, cwd=ROOT, env=env)
        if code:
            return code, 0
        passed, skipped = report_counts(report)
        print(f"用例通过 {passed}，跳过或待办 {skipped}")
        if not passed:
            print("没有实际执行的测试用例。")
            return 1, skipped
        return 0, skipped

    contracts = sorted((f for f in files if "/contract/" in f"/{f}"),
                       key=lambda p: (-(ROOT / p).stat().st_size, p))
    units = sorted((f for f in files if "/contract/" not in f"/{f}"),
                   key=lambda p: (-(ROOT / p).stat().st_size, p))

    # Contract tests spawn real serve/powershell subprocesses and are sensitive to
    # CPU oversubscription on small CI VMs: keep contract strictly serial in 1 worker
    # while unit tests run concurrently across the remaining workers.
    unit_workers = max(1, workers - (1 if contracts else 0))
    unit_chunk = max(8, len(units) // max(unit_workers * 3, 1)) if units else 1
    unit_batches = [units[i:i + unit_chunk] for i in range(0, len(units), unit_chunk)]
    total_batches = (1 if contracts else 0) + len(unit_batches)
    total_workers = (1 if contracts else 0) + (min(unit_workers, len(unit_batches)) if unit_batches else 0)
    print(
        f"并行执行：contract 1 个串行 worker（{len(contracts)} 文件）+ "
        f"unit {total_workers - (1 if contracts else 0)} 个并发 worker（{len(units)} 文件 / {len(unit_batches)} 批）...",
        flush=True,
    )

    work: queue.Queue[tuple[int, str, list[str]]] = queue.Queue()
    next_idx = 1
    if contracts:
        next_idx = 2
    for batch_files in unit_batches:
        work.put((next_idx, "unit", batch_files))
        next_idx += 1

    results: list[tuple[int, str, int, str, str, Path, float]] = []
    results_lock = threading.Lock()
    failed_event = threading.Event()
    port_stride = max(200, min(4000, (60000 - 10000) // max(1, total_workers)))

    def _exec_batch(batch_idx: int, kind: str, batch_files: list[str], slot: int) -> None:
        port_start = 10000 + slot * port_stride
        worker_env = {
            **env,
            "CCWA_TEST_PORT_START": str(port_start),
            "CCWA_TEST_PORT_STOP": str(port_start + port_stride),
        }
        report = folder / f"batch-{batch_idx}.xml"
        command = [PY, "-m", "pytest", *batch_files, *flags, "-rs", f"--junitxml={report}"]
        t0 = time.monotonic()
        proc = subprocess.run(command, cwd=ROOT, env=worker_env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        elapsed = time.monotonic() - t0
        rc = proc.returncode
        if rc == 5 and report.is_file():
            rc = 0
        with results_lock:
            results.append((batch_idx, kind, rc, proc.stdout, proc.stderr, report, elapsed))
            if rc != 0:
                failed_event.set()
                print(f"  [{kind} 批次 {batch_idx}/{total_batches} | W{slot + 1}] 失败(退出码 {rc})（{elapsed:.1f} 秒）", flush=True)
            else:
                print(f"  [{kind} 批次 {batch_idx}/{total_batches} | W{slot + 1}] 通过（{elapsed:.1f} 秒）", flush=True)

    def _contract_worker(slot: int) -> None:
        _exec_batch(1, "contract", contracts, slot)

    def _unit_worker(slot: int) -> None:
        while not failed_event.is_set():
            try:
                batch_idx, kind, batch_files = work.get_nowait()
            except queue.Empty:
                return
            _exec_batch(batch_idx, kind, batch_files, slot)

    with ThreadPoolExecutor(max_workers=total_workers) as pool:
        futs = []
        slot = 0
        if contracts:
            futs.append(pool.submit(_contract_worker, slot))
            slot += 1
        for _ in range(total_workers - slot):
            futs.append(pool.submit(_unit_worker, slot))
            slot += 1
        for fut in futs:
            fut.result()

    results.sort(key=lambda r: r[0])
    first_error = 0
    total_passed = 0
    total_skipped = 0
    for batch_idx, kind, rc, stdout, stderr, report, _ in results:
        if rc != 0:
            first_error = first_error or rc
            print(f"\n--- {kind} 批次 {batch_idx} 输出（退出码 {rc}）---", flush=True)
            if stdout:
                print(stdout.rstrip(), flush=True)
            if stderr:
                print(stderr.rstrip(), flush=True)
            continue
        passed, skipped = report_counts(report)
        total_passed += passed
        total_skipped += skipped
        if skipped:
            for line in stdout.splitlines():
                if line.startswith("SKIPPED "):
                    print(f"  [{kind} 批次 {batch_idx}] {line}", flush=True)
    if first_error:
        return first_error, 0
    print(f"用例通过 {total_passed}，跳过或待办 {total_skipped}（{total_workers} worker / {total_batches} 批次并行）")
    if not total_passed:
        print("没有实际执行的测试用例。")
        return 1, total_skipped
    return 0, total_skipped


def run_step(cmd: list[str], *, workers: int = 1, shard: tuple[int, int] | None = None) -> tuple[int, int]:
    env = {**os.environ, "CCWA_TEST_PYTHON": PY}
    is_pytest = cmd[:3] == [PY, "-m", "pytest"]
    is_node = cmd[:2] == ["node", "--test"]
    if not (is_pytest or is_node):
        return subprocess.call(cmd, cwd=ROOT, env=env), 0
    with tempfile.TemporaryDirectory(prefix="ccwa-check-") as folder:
        if is_pytest:
            return _run_pytest_sharded(cmd, env, Path(folder), workers, shard)
        report = Path(folder) / "tests.xml"
        command = [*cmd[:2], "--test-reporter=spec", "--test-reporter-destination=stdout",
                   "--test-reporter=junit", f"--test-reporter-destination={report}", *cmd[2:]]
        code = subprocess.call(command, cwd=ROOT, env=env)
        if code:
            return code, 0
        passed, skipped = report_counts(report)
        print(f"用例通过 {passed}，跳过或待办 {skipped}")
        if not passed:
            print("没有实际执行的测试用例。")
            return 1, skipped
        return 0, skipped


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    default_workers = 1
    ap = argparse.ArgumentParser(description="按清单运行完整自动检查")
    ap.add_argument("--list", action="store_true", help="只列出会跑哪些、各查什么")
    ap.add_argument("--keep-going", action="store_true", help="失败也继续，最后汇总")
    ap.add_argument("--workers", type=int, default=default_workers,
                    help="本机 pytest 并行 worker 数（默认 1 保证低配环境稳定；CI 请用 --shard 跨机并行）")
    ap.add_argument("--shard", type=str, default=None,
                    help="按 K/N 确定性切分 pytest 测试文件（例如 1/4），供 CI 多机并行运行")
    ap.add_argument("--planning-root", type=Path, help="另核对显式指定的规划材料并构建完整阅读站")
    ap.add_argument("--archive-root", type=Path, help="另核对历史功能索引的原需求归档，不作为新规划检查")
    args = ap.parse_args()
    shard = _parse_shard(args.shard)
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

    if not steps:
        print("verify_all: 检查清单为空。")
        return 1
    failed: list[str] = []
    partial: list[str] = []
    started = time.monotonic()
    for i, (stage, cmd, _) in enumerate(steps, 1):
        label = _label(cmd)
        print(f"\n===== [{i}/{len(steps)}] {stage}：{label}", flush=True)
        t = time.monotonic()
        try:
            code, skipped = run_step(cmd, workers=max(1, args.workers), shard=shard)
        except (OSError, ValueError, ET.ParseError) as exc:
            print(f"无法执行检查或核实结果：{exc}")
            code, skipped = 1, 0
        took = time.monotonic() - t
        if code != 0:
            print(f"----- 失败（退出码 {code}，{took:.0f} 秒）：{label}", flush=True)
            failed.append(label)
            if not args.keep_going:
                break
        elif skipped:
            partial.append(f"{label}（跳过或待办 {skipped} 项）")
            print(f"----- 部分通过（{took:.1f} 秒）", flush=True)
        else:
            print(f"----- 通过（{took:.1f} 秒）", flush=True)

    total = time.monotonic() - started
    print()
    if partial:
        print("verify_all: 以下检查有未验证项：")
        for entry in partial:
            print(f"  - {entry}")
    if failed:
        print(f"verify_all: {len(failed)} 条失败（共用时 {total:.0f} 秒）：")
        for f in failed:
            print(f"  - {f}")
        if i < len(steps):
            print(f"剩余 {len(steps) - i} 条未运行。要一次看全部结果加 --keep-going。")
        return 1
    if partial:
        print(f"verify_all: {len(steps) - len(partial)} 条通过，{len(partial)} 条部分通过（共用时 {total:.0f} 秒）")
        return 0
    print(f"verify_all: 全部 {len(steps)} 条通过（共用时 {total:.0f} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
