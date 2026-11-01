"""CLI 入口：让 AI agent（Claude Code / opencode / …）能直接调起代理并解析录制。

设计前提：**调用方是 agent，不是 shell 玩家**。因此：
  - 一律输出 JSON（字段稳定、可解析），不做花哨的人类排版；
  - 所有可能吐大内容的命令默认**截断**并显式标注 `truncated`——单条录制可达数 MB
    （一条 main 请求带完整 system prompt + 71~100 个工具的 JSON Schema），
    直接 cat jsonl 会当场炸掉 agent 的上下文；
  - 检索姿势由命令形状强制成「先窄后宽」：list/grep 只回摘要与片段 → 定位到 id → get 取详情。

进程模型（关键）：CLI 是**独立进程**，settings_guard 的模块状态（_patched 等）对它不可见。
所以 status/restore 一律以**磁盘事实**为准：`.patched` marker + settings.json 的真实内容，
绝不依赖内存状态。若检测到已有实例（GUI 或 daemon）在跑，就驱动它的 /api/*，而不是另起一个服务器
——两个进程同时 patch 同一个 settings.json 是灾难。

用法见 src/legacy_resources/AI_USAGE.md。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config as CFG          # noqa: E402
import capture_store          # noqa: E402
import classifier             # noqa: E402
import settings_guard         # noqa: E402

PID_FILE = CFG.CONFIG_DIR / "daemon.pid"   # 只记 CLI 起的 headless daemon；GUI 不写这个


# ===== 输出 =====

def _out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _die(code: str, msg: str, **extra) -> None:
    _out({"ok": False, "error_code": code, "error": msg, **extra})
    raise SystemExit(1)


# ===== 截断（上下文安全的命脉）=====

def _shrink(obj, max_str: int):
    """递归截断所有长字符串叶子。返回 (对象, 是否发生截断)。"""
    hit = False

    def walk(o):
        nonlocal hit
        if isinstance(o, str):
            if len(o) > max_str:
                hit = True
                return o[:max_str] + f"…[+{len(o) - max_str} chars truncated]"
            return o
        if isinstance(o, list):
            return [walk(x) for x in o]
        if isinstance(o, dict):
            return {k: walk(v) for k, v in o.items()}
        return o

    return walk(obj), hit


# ===== 实例发现 =====

def _read_port() -> int | None:
    try:
        return int(CFG.PORT_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _api(port: int, path: str, method: str = "GET", body: dict | None = None, timeout: float = 5.0):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=(json.dumps(body).encode("utf-8") if body is not None else None),
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:          # 409 already_running 等，body 里有结构化信息
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return None
    except (urllib.error.URLError, OSError, json.JSONDecodeError):
        return None


def _live_instance() -> int | None:
    """port.txt 指向的实例是否真活着（GUI 或 daemon 都算）。活着返回端口。"""
    port = _read_port()
    if not port:
        return None
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            pass
    except OSError:
        return None                              # 端口文件是陈的（上次的进程已死）
    return port if _api(port, "/api/proxy/status") is not None else None


def _daemon_pid() -> int | None:
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    try:
        if sys.platform == "win32":
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                                 capture_output=True, text=True, timeout=5).stdout
            return pid if str(pid) in out else None
        os.kill(pid, 0)                          # 信号 0 = 只探活不打扰
        return pid
    except (OSError, subprocess.SubprocessError):
        return None


# ===== 录制读取 =====

def _records(date: str | None, source: str = "") -> list[dict]:
    """某天的完整记录。走 capture_store 的统一访问器——260825 压实上线后，
    自己 open(f"{date}.jsonl") 的写法在压实过的天上会安静地读到空。"""
    return list(capture_store.iter_records(date, source))


_usage = classifier.usage_norm   # 键名归一的单一真源在 classifier（别再各抄一份，那正是这个 bug 的根因）


def _brief_idx(idx: dict) -> dict:
    """列表项（索引版）：字段同 _brief，原料来自 idx 行，kind 走 classify_idx——与 HTTP
    /api/captures 的 _public_summary 同源。list 不再为每条记录读完整 jsonl（260925 W18）。"""
    return {
        "id": idx.get("id"),
        "ts_start": idx.get("ts_start"),
        "kind": classifier.classify_idx(idx),
        "model": idx.get("model"),
        "path": idx.get("path"),
        "status": idx.get("status"),
        "ttft_ms": idx.get("ttft_ms"),
        "total_ms": idx.get("total_ms"),
        "usage": idx.get("usage"),
        "stop_reason": idx.get("stop_reason"),
        "has_error": idx.get("has_error"),
        "summary": idx.get("summary"),
    }


# ===== 命令 =====

def cmd_paths(a) -> None:
    today = time.strftime("%Y-%m-%d", time.localtime())
    today_f = capture_store.CAPTURES_DIR / f"{today}.jsonl"
    _out({
        "ok": True,
        "captures_dir": str(capture_store.CAPTURES_DIR),
        "today_file": str(today_f),
        "today_exists": today_f.exists(),
        "archives_dir": str(capture_store.ARCHIVES_DIR),
        "sources_dir": str(capture_store.SOURCES_DIR),
        "config_dir": str(CFG.CONFIG_DIR),
        "config_file": str(CFG.CONFIG_FILE),
        "log_file": str(CFG.LOG_FILE),
        "claude_settings": str(CFG.CLAUDE_SETTINGS),
        "note": "今天的录制是 append-only JSONL（一行一条）；**过去的天可能已被压实成 "
                "{date}.pack/ 目录**（内容寻址去重 + zstd，实测 30x），那不是能直接 parse 的 jsonl。"
                "一律用 list/grep 定位再用 get 取单条，别自己读文件。"
                "看别的机器导入的录制：给读取类命令加 --source <标签>（cc-wire-analyzer sources 列出有哪些）。",
    })


def cmd_dates(a) -> None:
    _out({"ok": True, "dates": CFG.list_capture_dates()})


def cmd_status(a) -> None:
    """代理状态。以磁盘事实为准（marker + settings.json），不依赖任何进程的内存状态。"""
    marker = settings_guard.check_orphan_backup()     # 只读：marker 在就说明处于 patch 态
    port = _live_instance()
    cur = None
    try:
        cur = json.loads(CFG.CLAUDE_SETTINGS.read_text(encoding="utf-8")) \
            .get("env", {}).get("ANTHROPIC_BASE_URL")
    except (OSError, json.JSONDecodeError):
        pass
    out = {
        "ok": True,
        "patched": marker is not None,
        "current_base_url": cur,
        "app_running": port is not None,
        "app_port": port,
        "daemon_pid": _daemon_pid(),
    }
    if marker:
        out["would_restore_to"] = marker["recovered_to"]
        out["had_key"] = marker["had_key"]
    if port:
        out["app_status"] = _api(port, "/api/proxy/status")
    _out(out)


def cmd_proxy_start(a) -> None:
    port = _live_instance()
    if port is None:
        # 没有活实例 → 起一个 headless daemon（脱离终端，agent 的 Bash 调用不会被挂住）
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "proxy", "start", "--_serve"]
        else:
            cmd = [sys.executable, str(Path(__file__).resolve()), "proxy", "start", "--_serve"]
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = 0x00000008 | 0x08000000   # DETACHED_PROCESS | CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True                   # POSIX：脱离进程组，父进程退出不带走它
        with open(os.devnull, "wb") as null:
            p = subprocess.Popen(cmd, stdin=null, stdout=null, stderr=null, **kwargs)
        CFG.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(p.pid), encoding="utf-8")
        t0 = time.time()
        while time.time() - t0 < 20:
            port = _live_instance()
            if port:
                break
            if p.poll() is not None:
                _die("daemon_died", f"代理进程启动即退出（exit={p.returncode}），查 {CFG.LOG_FILE}")
            time.sleep(0.3)
        if not port:
            _die("daemon_timeout", f"代理 20s 内未就绪，查 {CFG.LOG_FILE}")

    # 统一走 /api/proxy/start：patch settings.json 的逻辑只此一份（备份 + 快照 + 原子改写 + 写 marker）
    res = _api(port, "/api/proxy/start", "POST", {})
    if res is None:
        _die("api_failed", "代理已起但 /api/proxy/start 无响应")
    if res.get("error") == "already_running":
        _out({"ok": True, "already_running": True, "listen": res.get("listen"), "port": port})
        return
    _out({"ok": bool(res.get("running")), "port": port, **res})


def cmd_proxy_stop(a) -> None:
    port = _live_instance()
    result = {"ok": True, "restored": False, "daemon_killed": False}
    if port:
        res = _api(port, "/api/proxy/stop", "POST", {})
        if res:
            result["restored"] = res.get("restored_to") is not None
            result["restored_to"] = res.get("restored_to")
    # 只杀 CLI 自己起的 daemon；GUI 是用户开的窗口，无权替他关
    pid = _daemon_pid()
    if pid:
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                               capture_output=True, timeout=10)
            else:
                os.kill(pid, 15)
            result["daemon_killed"] = True
        except (OSError, subprocess.SubprocessError) as e:
            result["daemon_kill_error"] = str(e)
        PID_FILE.unlink(missing_ok=True)
    if not port and not pid:
        result["note"] = "没有在跑的实例。若 settings.json 仍是 patch 态，用 restore。"
    _out(result)


def cmd_restore(a) -> None:
    """强制把 settings.json 恢复原状——不依赖任何在跑的进程。

    这是 #3 的救命通道：进程被强杀 / 关机 / macOS Cmd+Q 绕过 Python 退出钩子时，
    settings.json 会被永久留在指向死代理端口的状态，CC 从此不通。
    以前唯一的自愈是「下次启动 GUI」；现在人和 AI 都能一条命令救回来。
    """
    port = _live_instance()
    if port:                                       # 有活实例 → 走正规停止路径
        res = _api(port, "/api/proxy/stop", "POST", {})
        if res is not None:
            _out({"ok": True, "via": "running_app", "restored_to": res.get("restored_to")})
            return
    orphan = settings_guard.check_orphan_backup()   # 无实例 → 读 marker 自己恢复
    if not orphan:
        _out({"ok": True, "via": "marker", "restored": False,
              "note": "没有 patch 态残留（marker 不存在），settings.json 无需恢复。"})
        return
    settings_guard.recover_from_orphan(orphan)
    _out({"ok": True, "via": "marker", "restored": True,
          "restored_to": orphan["recovered_to"], "had_key": orphan["had_key"],
          "was": orphan.get("orphan_base_url")})


def cmd_list(a) -> None:
    """摘要列表。走索引（与 HTTP /api/captures 同源）——全量读整天的 jsonl 大流量天要秒级，
    且 --kind 必须在算 total 之前过滤：total 是分页依据，算的是过滤前的数量时翻页会翻出
    空页或漏条（260925 对照表 W18，与 list_captures 的注释同一条理由）。"""
    src = getattr(a, "source", "")
    entries = capture_store.list_index(
        a.date, exclude_session=a.exclude_session, session=a.session, source=src)
    if a.kind:
        import classifier
        entries = [e for e in entries if classifier.classify_idx(e) == a.kind]
    total = len(entries)
    items = [_brief_idx(e) for e in entries[::-1][a.offset:a.offset + a.limit]]   # 最新的在前
    _out({"ok": True, "date": a.date or time.strftime("%Y-%m-%d", time.localtime()),
          "source": src, "total": total, "returned": len(items), "items": items})


def cmd_get(a) -> None:
    # 收口到 capture_store.get_capture：它优先走索引 off/len 直接定位（压实态也一样），
    # 找不到才扫描兜底。CLI 原本自己逐行读整天再比对 id——大流量天要秒级，且压实后读不到。
    src = getattr(a, "source", "")
    rec = capture_store.get_capture(a.id, a.date or None, source=src)
    if rec is None:
        _die("not_found", f"找不到记录 {a.id}")

    body = (rec.get("request") or {}).get("body") or {}
    parts = {
        "all": rec,
        "request": rec.get("request"),
        "response": rec.get("response"),
        "system": body.get("system"),
        "messages": body.get("messages"),
        "tools": [t.get("name") for t in (body.get("tools") or []) if isinstance(t, dict)],
        "meta": {k: v for k, v in rec.items() if k not in ("request", "response")},
    }
    if a.part not in parts:
        _die("bad_part", f"--part 只能是 {list(parts)}")
    data = parts[a.part]
    truncated = False
    if not a.full:
        data, truncated = _shrink(data, a.max_chars)
    _out({"ok": True, "id": a.id, "kind": classifier.classify(rec), "part": a.part,
          "truncated": truncated,
          "hint": ("已按 --max-chars 截断长文本；要完整内容用 --full（当心上下文）" if truncated else None),
          "data": data})


# grep 的可搜区域。**`all` 不含 `tools`**：工具定义每个请求全量重发（实测占请求体
# 44%），进默认集合等于让每条命中都混进同一份静态 schema。要搜它显式 `--in tools`。
# 260801 之前 `all` 只有前三项，覆盖率 14%——而 0 命中与「搜遍了没有」在输出上完全
# 无法区分，agent 会把假阴性当否定证据用（详见 issues/closed/260801_检索层盲区）。
# grep 的区域常量（_GREP_AREAS / _GREP_ALL）与 _grep_fields 已于 260802 搬到
# capture_store（HTTP 与 CLI 共用，单一真源；避免 CLI/HTTP 各抄一份的分叉）。


def cmd_grep(a) -> None:
    # 核心逻辑在 capture_store.grep（HTTP 与 CLI 共用，单一真源）。
    r = capture_store.grep(a.date, a.pattern, in_=a.in_, limit=a.limit, case=a.case, fixed=a.fixed,
                           source=getattr(a, "source", ""),
                           exclude_session=a.exclude_session, session=a.session)
    if not r.get("ok") and r.get("error") == "bad_pattern":
        _die("bad_pattern", r.get("message", "正则错误"))   # 保留 CLI 非零退出语义
    _out(r)


def cmd_dag(a) -> None:
    dag = classifier.build_dag(capture_store.list_index(
        a.date, exclude_session=a.exclude_session, session=a.session,
        source=getattr(a, "source", "")))
    _out({"ok": True, **dag,
          "note": "主线/子代理判别取自上游权威位（计费头 cc_is_subagent），泳道键=CC 会话 id；"
                  "子代理另按派生实例分列，trigger 边指向该实例的首条请求。"})


def cmd_doctor(a) -> None:
    """配置体检（只读）。与 GUI 顶部横幅同一份结果。"""
    import doctor
    port = _read_port()          # 有实例在跑就带上监听口（self_reference 规则要用）
    _out(doctor.check(port))


def cmd_errors(a) -> None:
    """失败聚合：按上游错误消息归并当天所有失败，附请求侧关键字段。诊断入口。"""
    import diagnose
    _out(diagnose.aggregate(capture_store.list_index(
        a.date, exclude_session=a.exclude_session, session=a.session,
        source=getattr(a, "source", "")), limit=a.limit))


def cmd_stats(a) -> None:
    # 核心逻辑在 capture_store.stats（HTTP 与 CLI 共用，单一真源）。
    _out(capture_store.stats(a.date, a.exclude_session, a.session, getattr(a, "source", "")))


def cmd_unknowns(a) -> None:
    """盲区雷达：已知集合外的值。**只读**，不需要代理在跑、不碰 settings.json。

    此前只有 HTTP 一面，而本机自审工作流规定走 CLI —— 想看一眼未知就得起 serve，
    而 serve 会 patch 用户真 settings.json（`.claude/workflows/self-audit.md` 铁律 1 是"只读"）。
    分析面一律要有 CLI 入口。"""
    _out(capture_store.unknowns(a.date, a.exclude_session, a.session, getattr(a, "source", "")))


def cmd_trends(a) -> None:
    """跨天失败趋势。与 /api/diagnose/trends 同源（diagnose.trends + span_dates）。"""
    import diagnose
    span = max(1, min(30, a.span))
    src = getattr(a, "source", "")
    by_date = {}
    for d in diagnose.span_dates(span):
        try:
            by_date[d] = capture_store.list_index(d, a.exclude_session, a.session, src)
        except capture_store.StoreError:
            by_date[d] = []          # 无录制日 → 空，曲线记 0（与路由同语义）
    _out({"ok": True, **diagnose.trends(by_date, model=(a.model or None),
                                        kind=(a.kind or None), limit=a.limit)})


def cmd_clear(a) -> None:
    if a.older_than is not None:
        removed = capture_store.enforce_retention(a.older_than)
        _out({"ok": True, "mode": "older_than", "days": a.older_than, "removed": removed})
        return
    if not a.date:
        _die("bad_args", "要么 --date YYYY-MM-DD，要么 --older-than N")
    src = getattr(a, "source", "")
    try:
        if a.mode == "archive":
            info = capture_store.archive_date(a.date, source=src, label=a.label,
                                              keep=False)
            _out({"ok": True, "mode": "archive", **info})
        else:
            _out({"ok": True, "mode": "purge", "date": a.date, "source": src,
                  "removed": capture_store.purge_date(a.date, src)})
    except capture_store.StoreError as e:
        _die(e.code, str(e))


def cmd_compact(a) -> None:
    """压实：原地缩小，**不删任何东西**，之后照常查看（与 clear --mode archive 的区别在这）。"""
    src = getattr(a, "source", "")
    dates = [a.date] if a.date else [
        d for d in capture_store.list_dates(src)
        if d != time.strftime("%Y-%m-%d", time.localtime())
        and not capture_store.is_packed(d, src)]
    if a.older_than is not None:
        import datetime as _dt
        cutoff = (_dt.date.today() - _dt.timedelta(days=a.older_than)).isoformat()
        dates = [d for d in dates if d < cutoff]
    done, failed = [], []
    for d in dates:
        try:
            done.append(capture_store.compact_date(d, src))
        except capture_store.StoreError as e:
            failed.append({"date": d, "error_code": e.code, "error": str(e)})
    _out({"ok": not failed or bool(done), "compacted": done, "failed": failed,
          "saved_bytes": sum(x["saved_bytes"] for x in done)})


def cmd_uncompact(a) -> None:
    if not a.date:
        _die("bad_args", "要 --date YYYY-MM-DD")
    try:
        _out({"ok": True, **capture_store.uncompact_date(a.date, getattr(a, "source", ""))})
    except capture_store.StoreError as e:
        _die(e.code, str(e))


def cmd_freeze(a) -> None:
    """冷藏：深压收进 captures/cold/，**这天从日期列表里消失**，要看先 thaw。

    与 compact 的区别：compact 之后照常查看（读取侧透明），冷藏之后不能直接翻——
    它拿掉的正是随机访问，换来实测再省约 4 倍的体积。
    """
    src = getattr(a, "source", "")
    if a.date:
        try:
            _out({"ok": True, "frozen": [capture_store.freeze_date(a.date, src)], "failed": []})
        except capture_store.StoreError as e:
            _die(e.code, str(e))
        return
    days = a.older_than
    if days is None:
        days = (CFG.get_config().get("cold_storage") or {}).get("days") or 0
    r = capture_store.sweep_cold(days, src)
    _out({"ok": bool(r["frozen"]) or not r["failed"], **r})


def cmd_thaw(a) -> None:
    if not a.date:
        _die("bad_args", "要 --date YYYY-MM-DD")
    try:
        _out({"ok": True, **capture_store.thaw_date(a.date, getattr(a, "source", ""))})
    except capture_store.StoreError as e:
        _die(e.code, str(e))


def cmd_cold(a) -> None:
    """冷藏清单。不解压，只读每个文件的首行说明。"""
    src = getattr(a, "source", "")
    items = capture_store.list_cold(src)
    _out({"ok": True, "source": src, "items": items,
          "bytes": sum(x["size"] for x in items),
          "hint": "点开某一天前先 thaw --date；冷藏的天不出现在 dates 里"})


def cmd_archive(a) -> None:
    """归档成单文件 .ccwa（可拷到另一台机器 import）。默认保留原录制，要清理加 --clear。"""
    if not a.date:
        _die("bad_args", "要 --date YYYY-MM-DD")
    try:
        _out({"ok": True, **capture_store.archive_date(
            a.date, source=getattr(a, "source", ""), label=a.label, keep=not a.clear)})
    except capture_store.StoreError as e:
        _die(e.code, str(e))


def cmd_import(a) -> None:
    try:
        _out({"ok": True, **capture_store.import_archive(a.file, a.label)})
    except capture_store.StoreError as e:
        _die(e.code, str(e))


def cmd_sources(a) -> None:
    if a.delete:
        try:
            _out({"ok": True, "deleted": capture_store.delete_source(a.delete)})
        except capture_store.StoreError as e:
            _die(e.code, str(e))
        return
    _out({"ok": True, "sources": capture_store.list_sources(),
          "archives": capture_store.list_archives(),
          "note": "sources = 从别的机器导入的录制（--source <标签> 传给 list/get/grep/dag/stats）；"
                  "archives = 本机产出的可搬运单文件。"})


def _serve() -> None:
    """headless 服务（被 daemon 子进程调用）：只起 Flask，不 patch settings——
    patch 由父进程随后 POST /api/proxy/start 触发，保证「改用户 settings.json」这件事
    全项目只有一条代码路径。

    运行模式、自动冷藏与 pid 文件和 desktop 的 serve 同一套（260925 W05）：此前这里
    不设 run_mode（实例总览显示成开发模式）、不起冷藏线程、不写 serve.pid（`proxy stop`
    只能靠撞端口的 HTTP 找它）。"""
    CFG.setup_logging()
    import logging
    import app as flask_app
    port = CFG.find_free_port()
    if not port:
        raise SystemExit("无空闲端口（5051-5100 全占用）")
    flask_app.set_listen_port(port)
    CFG.write_port(port)
    flask_app.set_run_mode("serve")
    flask_app.start_cold_housekeeper()
    logging.getLogger(__name__).info(
        "=== started mode=serve(cli) pid=%s version=%s port=%s ===",
        os.getpid(), flask_app.VERSION, port)
    CFG.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    (CFG.CONFIG_DIR / "serve.pid").write_text(str(os.getpid()), encoding="utf-8")
    flask_app.app.run(host="127.0.0.1", port=port, debug=False,
                      use_reloader=False, threaded=True)


def _source_arg(sp) -> None:
    """外来录制来源标签。空 = 本机录制。
    与 --session 一样，**新加读取面必须一并挂上**——挂漏了的表现是"导入了但那条命令看不见"，
    而不是报错（260802 grep/stats/unknowns 漏挂 --session 就是这个形状）。"""
    sp.add_argument("--source", default="",
                    help="看导入的外来录制（sources/<标签>/），默认看本机录制")


def _session_args(sp) -> None:
    """**所有检查面**共用的会话过滤参数（与 HTTP API 的 session/exclude_session 同语义，
    前缀匹配）。典型场景：一个 CC 干活、另一个 CC 审计时，排除审计者自身的会话线——
    审计方每查一次就往同一份录制里加一条自己的请求，自我污染是递增的。
    新加检查面时必须一并挂上它：260802 的 grep/stats/unknowns 就是漏挂的三个。"""
    sp.add_argument("--session", default="",
                    help="只看该会话 id（前缀匹配，可只给前几字符）")
    sp.add_argument("--exclude-session", dest="exclude_session", default="",
                    help="排除该会话 id（前缀匹配）——审计别的 CC 时排除审计者自身")


def main(argv=None) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Windows 控制台默认 GBK，中文/✓ 会炸
    except Exception:
        pass

    p = argparse.ArgumentParser(
        prog="cc-wire-analyzer",
        description="CC Wire Analyzer CLI —— 给 AI agent 用的代理控制与录制解析（输出全为 JSON）。")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("paths", help="数据目录/当天录制/日志/settings.json 的路径（agent 第一步）").set_defaults(fn=cmd_paths)
    sub.add_parser("dates", help="有哪些日期的录制（含条数与体积）").set_defaults(fn=cmd_dates)
    sub.add_parser("status", help="代理是否处于 patch 态、当前 BASE_URL、实例是否在跑").set_defaults(fn=cmd_status)
    sub.add_parser("restore", help="强制恢复 settings.json（进程被强杀/关机后救 CC 用）").set_defaults(fn=cmd_restore)

    pp = sub.add_parser("proxy", help="代理控制")
    psub = pp.add_subparsers(dest="sub", required=True)
    ps = psub.add_parser("start", help="启动代理（无实例则起 headless daemon，不挂住调用方）")
    ps.add_argument("--_serve", action="store_true", help=argparse.SUPPRESS)  # daemon 子进程内部用
    ps.set_defaults(fn=cmd_proxy_start)
    psub.add_parser("stop", help="停止代理并恢复 settings.json").set_defaults(fn=cmd_proxy_stop)
    psub.add_parser("status", help="同顶层 status").set_defaults(fn=cmd_status)

    pl = sub.add_parser("list", help="录制摘要列表（不含 body，最新在前）")
    pl.add_argument("--date"); pl.add_argument("--limit", type=int, default=50)
    pl.add_argument("--offset", type=int, default=0)
    pl.add_argument("--kind", choices=classifier.KIND_ORDER)
    _session_args(pl)
    _source_arg(pl)
    pl.set_defaults(fn=cmd_list)

    pg = sub.add_parser("get", help="取单条记录（默认截断长文本，防炸上下文）")
    pg.add_argument("id"); pg.add_argument("--date")
    pg.add_argument("--part", default="meta",
                    choices=["all", "meta", "request", "response", "system", "messages", "tools"])
    pg.add_argument("--max-chars", dest="max_chars", type=int, default=2000,
                    help="单个字符串字段最多保留多少字符（默认 2000）")
    pg.add_argument("--full", action="store_true", help="不截断（当心：单条可达数 MB）")
    _source_arg(pg)
    pg.set_defaults(fn=cmd_get)

    pr = sub.add_parser("grep", help="在录制里搜文本，只回 id + 片段")
    pr.add_argument("pattern"); pr.add_argument("--date")
    pr.add_argument("--in", dest="in_", default="all", choices=["all", *capture_store._GREP_AREAS],
                    help="搜哪个区域；all=除 tools 外全部（tools 每请求全量重发，噪音大，要搜请显式指定）")
    pr.add_argument("--fixed", action="store_true", help="按字面量而非正则")
    pr.add_argument("--case", action="store_true", help="区分大小写")
    pr.add_argument("--limit", type=int, default=50,
                    help="默认与 HTTP 搜索一致（50）")
    _session_args(pr)
    _source_arg(pr)
    pr.set_defaults(fn=cmd_grep)

    pd = sub.add_parser("dag", help="时序 DAG（泳道/节点/边）")
    pd.add_argument("--date"); _session_args(pd)
    _source_arg(pd)
    pd.set_defaults(fn=cmd_dag)

    pdoc = sub.add_parser("doctor", help="配置体检（只读，不改任何文件）")
    pdoc.set_defaults(fn=cmd_doctor)

    perr = sub.add_parser("errors", help="失败聚合（按上游错误消息归并 + 请求侧字段）")
    perr.add_argument("--date")
    perr.add_argument("--limit", type=int, default=20, help="最多回几组（默认 20）")
    _session_args(perr)
    _source_arg(perr)
    perr.set_defaults(fn=cmd_errors)

    pt = sub.add_parser("stats", help="当日聚合：kind/模型/状态/token/耗时分位")
    pt.add_argument("--date"); _session_args(pt)
    _source_arg(pt)
    pt.set_defaults(fn=cmd_stats)

    pu = sub.add_parser("unknowns", help="盲区雷达：已知集合外的值（协议演进 / 录制盲区）")
    pu.add_argument("--date"); _session_args(pu)
    _source_arg(pu)
    pu.set_defaults(fn=cmd_unknowns)

    ptr = sub.add_parser("trends", help="跨天失败趋势（跨天归并 + 每日曲线 + host/版本切片）")
    ptr.add_argument("--span", type=int, default=7, help="看最近几天（默认 7，clamp 到 1-30）")
    ptr.add_argument("--model", default="", help="只看该 model")
    ptr.add_argument("--kind", default="", choices=["", *classifier.KIND_ORDER],
                     help="只看该 kind")
    ptr.add_argument("--limit", type=int, default=20, help="最多回几组（默认 20）")
    _session_args(ptr)
    _source_arg(ptr)
    ptr.set_defaults(fn=cmd_trends)

    pc = sub.add_parser("clear", help="清除录制（删除；archive 模式先归档再删）")
    pc.add_argument("--date"); pc.add_argument("--mode", default="purge", choices=["purge", "archive"])
    pc.add_argument("--older-than", dest="older_than", type=int, help="删早于 N 天的全部录制")
    pc.add_argument("--label", default="", help="archive 模式的归档标签（机器名等）")
    _source_arg(pc)
    pc.set_defaults(fn=cmd_clear)

    pk = sub.add_parser("compact", help="压实录制（原地缩小约 20-30x，不删数据，照常查看）")
    pk.add_argument("--date", help="指定某天；不给则压实全部未压实的过去日期")
    pk.add_argument("--older-than", dest="older_than", type=int, help="只压实早于 N 天的")
    _source_arg(pk)
    pk.set_defaults(fn=cmd_compact)

    pun = sub.add_parser("uncompact", help="把压实的一天还原回 jsonl")
    pun.add_argument("--date")
    _source_arg(pun)
    pun.set_defaults(fn=cmd_uncompact)

    pfz = sub.add_parser("freeze", help="冷藏录制（深压收起，比压实再省约 4x；要看先 thaw）")
    pfz.add_argument("--date", help="指定某天；不给则按「多久没点开过」扫一轮")
    pfz.add_argument("--older-than", dest="older_than", type=int,
                     help="冷藏超过 N 天没点开过的（默认取设置里的天数）")
    _source_arg(pfz)
    pfz.set_defaults(fn=cmd_freeze)

    pth = sub.add_parser("thaw", help="解冻冷藏的一天，让它回到日期列表")
    pth.add_argument("--date")
    _source_arg(pth)
    pth.set_defaults(fn=cmd_thaw)

    pcd = sub.add_parser("cold", help="冷藏清单（哪些天被收起来了）")
    _source_arg(pcd)
    pcd.set_defaults(fn=cmd_cold)

    pa = sub.add_parser("archive", help="归档成单文件 .ccwa（可拷到另一台机器 import）")
    pa.add_argument("--date")
    pa.add_argument("--label", default="", help="来源标签（机器名等），会写进归档并作为导入默认标签")
    pa.add_argument("--clear", action="store_true", help="归档后删除原录制（默认保留）")
    _source_arg(pa)
    pa.set_defaults(fn=cmd_archive)

    pi = sub.add_parser("import", help="导入 .ccwa 到 sources/<标签>/（外来录制独立命名空间）")
    pi.add_argument("file", help=".ccwa 文件路径")
    pi.add_argument("--label", default="", help="来源标签（默认取归档里记的）")
    pi.set_defaults(fn=cmd_import)

    psrc = sub.add_parser("sources", help="已导入的外来录制来源 + 本机归档清单")
    psrc.add_argument("--delete", default="", help="删掉某个来源（整个标签目录）")
    psrc.set_defaults(fn=cmd_sources)

    a = p.parse_args(argv)
    if getattr(a, "_serve", False):     # daemon 子进程：进来就是当服务器，不走命令分发
        _serve()
        return
    a.fn(a)


if __name__ == "__main__":
    main()
