"""就地更新：查 → 下载 → 校验 → 替换重启（issue 260808）。

**这是"点一下就换好"，不是"自动升级"。** 区别不是措辞：本工具在录制期间持有用户
`settings.json` 的 patch 态，一个背着用户替换自己二进制、还要重启进程的后台任务，
是这个项目最不该有的东西。所以这里没有定时检查、没有静默安装，每一步都对应一次用户点击；
录制中拒绝替换（**不代劳停止**——停代理要写用户的配置，那不该由"我想升级"顺带触发）。

安全边界见 `docs/3-development/开发约定.md`「自更新只做用户点的那一步，且只认硬编码的那一个来源」。四条最要紧的：

1. 仓库地址**硬编码**，不接受任何可配置的下载源。这是个无需认证的本机 HTTP 接口，
   一旦下载地址可配置，它就成了"让本机下载并运行任意二进制"的入口。
2. 只走 https，且**逐跳**校验重定向目标的 host——GitHub 的资产下载必然重定向到对象
   存储，只查第一跳等于没查。
3. 有 `SHA256SUMS.txt` 就强制比对；没有（老版本的 release）就**明说没有**并把实测
   SHA-256 摆出来，绝不假装验过了。默默降级比不做更糟（惯犯 bug ③ 的形状）。
4. 先落 `.part`，校验通过才改名——半成品永远不会被当成可执行的更新包。
"""
from __future__ import annotations

import hashlib
import itertools
import json
import logging
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

try:
    import certifi
except ImportError:            # 裸 python 跑源码模式可能没装；此时回落系统默认路径
    certifi = None

import config as CFG
import tls_util

log = logging.getLogger(__name__)

# ===== 硬编码的来源（不变量 10 第 1 条：这几个常量不许变成配置项）=====
REPO = "FuHehe12/cc-wire-analyzer"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
SUMS_ASSET = "SHA256SUMS.txt"

# 允许的下载主机（后缀匹配，含子域）。GitHub 的 release 资产 302 到 objects.githubusercontent.com，
# 所以两个域都要在名单里；名单之外的任何一跳都直接中止下载。
ALLOWED_HOST_SUFFIXES = ("github.com", "githubusercontent.com")

UPDATES_DIR = CFG.CONFIG_DIR / "updates"
# 被替换掉的旧 exe 改名成这个后缀留在原地（运行中的文件不能删、但能改名），下次启动清理。
OLD_SUFFIX = ".old"
STAGING_SUFFIX = ".new"

_HTTP_TIMEOUT = 15          # 查 release / 取校验和：小请求
_READ_TIMEOUT = 60          # 下载：单次 read 的上限，整体不设死限（30MB 走代理可能很慢）
_CHUNK = 64 * 1024
_MAX_ASSET_BYTES = 400 * 1024 * 1024   # 资产体积上限，防"下载到天荒地老"

_lock = threading.Lock()
_cancel = threading.Event()
_thread: threading.Thread | None = None
_part_seq = itertools.count()          # staging 文件名序号（见 _staging_path）

# 单一状态机。phase: idle / checking / starting / downloading / verifying / ready / applying / error
# starting = 下载任务已占位、线程还没连上 GitHub（拉校验和 + connect 都在这个窗口里）。
# 260809 事故前没有这个态，phase 从点击到连上 GitHub 一直是 idle——
# 单 flight 查重与用户可见的"没反应"两个 bug 都长在那个窗口上。
_state: dict = {
    "phase": "idle",
    "latest": None,
    "has_update": False,
    "asset": None,          # {"name","size","url"}
    "downloaded": 0,
    "total": 0,
    "path": None,           # 校验通过后的本地文件
    "sha256": None,
    "sha256_verified": False,
    "error": None,
}


def _set(**kw) -> None:
    with _lock:
        _state.update(kw)


def _snapshot() -> dict:
    with _lock:
        return dict(_state)


# ===== 版本 =====

def _parts(v: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", re.split(r"[-+]", str(v), 1)[0])] or [0]


def cmp_version(a: str, b: str) -> int:
    """语义比较，`a` 比 `b` 新则 > 0。预发布后缀不参与比较（与前端 cmpVer 同规则）。"""
    pa, pb = _parts(a), _parts(b)
    for i in range(max(len(pa), len(pb))):
        d = (pa[i] if i < len(pa) else 0) - (pb[i] if i < len(pb) else 0)
        if d:
            return d
    return 0


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def current_exe() -> Path | None:
    """冻结态下正在运行的那个 exe。源码模式返回 None（没有"可替换的产物"这回事）。"""
    return Path(sys.executable).resolve() if is_frozen() else None


def current_bundle() -> Path | None:
    """冻结态 darwin 下正在运行的 `.app` bundle 根（Contents 的上一级）。

    布局不像 .app（裸二进制等非正式安装）返回 None——apply 据此回落 Finder 指路，
    与笼统的"不支持"区分开（同 preflight 给原因码的思路）。
    """
    if not is_frozen() or sys.platform != "darwin":
        return None
    exe = Path(sys.executable).resolve()
    # .../cc-wire-analyzer.app/Contents/MacOS/cc-wire-analyzer
    if exe.parent.name == "MacOS" and exe.parent.parent.name == "Contents":
        bundle = exe.parent.parent.parent
        return bundle if bundle.suffix == ".app" else None
    return None


# ===== HTTP：每一跳都校验 host =====

def _assert_allowed(url: str) -> None:
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if p.scheme != "https":
        raise ValueError(f"拒绝非 https 地址：{url[:120]}")
    if not any(host == s or host.endswith("." + s) for s in ALLOWED_HOST_SUFFIXES):
        raise ValueError(f"拒绝名单外的主机：{host}")


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    """重定向的**每一跳**都过白名单。

    只校验最初那个 URL 是不够的：GitHub 的 release 资产必然 302 到对象存储，而一个被劫持的
    重定向可以把下载指向任何地方——那正是"下载并执行二进制"这条路径上最危险的一跳。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _assert_allowed(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _ca_context() -> ssl.SSLContext | None:
    """CA 信任源。260916 修在本模块单点，260919 翻译事故后抽到 tls_util 全 app 共享——
    语义原样（非 win32 且 certifi 在 → certifi context，否则 None 走系统默认），理由与
    否决记录见 tls_util 模块 docstring。本函数保留给 update_selftest 与本模块引用。"""
    return tls_util.ca_context()


def _opener() -> urllib.request.OpenerDirector:
    # 代理语义（getproxies 读系统代理，与浏览器同路）与 CA 信任源统一在 tls_util.opener
    # （260919）；本模块额外挂重定向逐跳白名单（不变量 10 第 2 条）。
    return tls_util.opener(_GuardedRedirect())


def _headers(version: str) -> dict:
    # GitHub API 强制要求 UA。带上版本号纯粹是为了对方日志可读，**不发送任何与用户有关的信息**。
    return {"Accept": "application/vnd.github+json",
            "User-Agent": f"cc-wire-analyzer/{version}"}


def _get_bytes(url: str, version: str, timeout: int = _HTTP_TIMEOUT) -> bytes:
    _assert_allowed(url)
    req = urllib.request.Request(url, headers=_headers(version))
    with _opener().open(req, timeout=timeout) as r:
        return r.read(4 * 1024 * 1024)      # 只用来读 JSON / 校验和文件，有界


# ===== 查更新 =====

def _pick_asset(assets: list[dict]) -> dict | None:
    """挑本平台的资产。**按模式匹配，不按固定文件名**——资产名从 260808 起带版本号
    （`cc-wire-analyzer-v0.4.11-windows.exe`），写死名字下个版本就找不到了。"""
    want_ext, want_tag = (".exe", "windows") if sys.platform == "win32" else (".zip", "macos")
    for a in assets:
        name = (a.get("name") or "").lower()
        if name.endswith(want_ext) and want_tag in name:
            return {"name": a.get("name"), "size": int(a.get("size") or 0),
                    "url": a.get("browser_download_url") or ""}
    return None


_ACTIVE_PHASES = ("starting", "downloading", "verifying", "applying")


def check(version: str) -> dict:
    """查 GitHub 最新 release。**只读**，不写盘、不下载。

    失败不抛给调用方——网络不通是这个功能最常见的结局（GitHub 在很多网络下要走代理），
    返回结构化的 `error` + 手动下载地址，比一个 500 有用。

    下载/安装进行中不碰 phase：旧版无条件 `_set(phase="checking"→"idle")`，
    用户在下载中点一次「检查更新」，进行中的任务状态就被盖回 idle，
    前端轮询把 idle 当终态当场停表（260809 事故链上的一环）。
    """
    active = _snapshot()["phase"] in _ACTIVE_PHASES
    if not active:
        _set(phase="checking", error=None)
    try:
        data = json.loads(_get_bytes(API_LATEST, version).decode("utf-8", "replace"))
        latest = (data.get("tag_name") or "").lstrip("vV")
        if not latest:
            raise ValueError("release 没有 tag_name")
        asset = _pick_asset(data.get("assets") or [])
        has = cmp_version(latest, version) > 0
        if active:
            _set(latest=latest, has_update=has, asset=asset)
        else:
            _set(phase="idle", latest=latest, has_update=has, asset=asset, error=None)
        return {"ok": True, "current": version, "latest": latest, "has_update": has,
                "asset": asset, "phase": _snapshot()["phase"],
                "releases_url": RELEASES_PAGE,
                "notes_url": data.get("html_url") or RELEASES_PAGE,
                "updates_dir": str(UPDATES_DIR), **_capability(asset)}
    except Exception as e:                      # noqa: BLE001 —— 网络异常形态太多，一律降级
        log.warning("检查更新失败：%s", e)
        if not active:
            _set(phase="idle", error=str(e))
        return {"ok": False, "current": version, "error": str(e),
                "phase": _snapshot()["phase"],
                "releases_url": RELEASES_PAGE, "updates_dir": str(UPDATES_DIR),
                **_capability(None)}


def _capability(asset: dict | None) -> dict:
    """这台机器上"点一下就换好"能走到哪一步——UI 与 agent 都要据此决定显示什么。

    三种不能就地替换的处境，**分别给出原因**：一句笼统的"不支持"会让用户以为是坏了。
    """
    if not is_frozen():
        return {"can_apply": False, "apply_reason": "source",
                "in_place": False}
    if sys.platform == "win32":
        return {"can_apply": bool(asset), "apply_reason": "" if asset else "no_asset",
                "in_place": True}
    # macOS：能解析出 .app bundle 就就地换（260919 起，与 ditto 解压修复同版；
    # 隔离属性/签名顾虑已被实测拆弹——urllib 下载不设隔离属性，ditto 解压保真签名）。
    # 解析不出（裸二进制等布局）回落 Finder 指路，UI 与 agent 都据 in_place 分叉。
    return {"can_apply": bool(asset), "apply_reason": "" if asset else "no_asset",
            "in_place": current_bundle() is not None}


# ===== 下载 =====

def _sums_map(text: str) -> dict[str, str]:
    """解析 `SHA256SUMS.txt`：`<64位hex>␣␣<文件名>`，文件名可能带 `*` 前缀（二进制模式）。"""
    out = {}
    for line in text.splitlines():
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if m:
            out[m.group(2)] = m.group(1).lower()
    return out


def _fetch_sums(version: str, tag_assets: list[dict], name: str) -> str | None:
    for a in tag_assets:
        if (a.get("name") or "") == SUMS_ASSET:
            try:
                text = _get_bytes(a.get("browser_download_url") or "", version).decode("utf-8", "replace")
                return _sums_map(text).get(name)
            except Exception as e:              # noqa: BLE001
                log.warning("取校验和失败：%s", e)
                return None
    return None


def _staging_path(dest: Path) -> Path:
    """本次下载独有的临时文件名。**每次调用都不同**。

    260809 事故的另一半：并发守卫被绕过时，N 个线程写**同一个** `.part`，
    第一个下完的线程改名时别的线程还持有句柄 → WinError 32「另一个程序正在使用
    此文件」直接糊到用户脸上。单 flight（start_download 的锁内占位）让并发写者
    在正常情况下不存在；文件名唯一是纵深防御——万一守卫未来再被绕过，
    两个写者各写各的文件，rename 不再撞句柄，最坏结果是重复下载浪费带宽，
    而不是一个看不懂的报错。
    """
    return dest.with_name(f"{dest.name}.{os.getpid()}.{next(_part_seq)}.part")


def _download(version: str, asset: dict) -> None:
    """后台线程：拉校验和 → 下载 → 校验 → 改名。任何一步失败都把半成品删掉。"""
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    dest = UPDATES_DIR / asset["name"]
    part = _staging_path(dest)
    try:
        # 校验和清单在线程内拉（旧版在请求 handler 里同步拉，走代理要数秒——
        # 那几秒既是前端"点了没反应"的窗口，也是单 flight 查重失效的窗口）。
        expect = None
        try:
            data = json.loads(_get_bytes(API_LATEST, version).decode("utf-8", "replace"))
            expect = _fetch_sums(version, data.get("assets") or [], asset["name"])
        except Exception as e:                   # noqa: BLE001
            log.warning("取校验和清单失败（继续下载，届时标注未校验）：%s", e)
        # 开工前把更新目录清空（**包括同名的那一份与历史遗留的 .part**）。只留一份、不攒是次要的；
        # 要紧的是：留着同名旧文件时，这一轮下载失败**不会**留下"空目录"，而是留下一个
        # 看起来完好、实际来路不明的 exe 躺在更新目录里等人双击（自测抓到，260808）。
        for stale in UPDATES_DIR.glob("*"):
            if stale.is_file() and stale != part:
                try:
                    stale.unlink()
                except OSError:
                    pass
        _assert_allowed(asset["url"])
        req = urllib.request.Request(asset["url"], headers=_headers(version))
        h = hashlib.sha256()
        got = 0
        with _opener().open(req, timeout=_READ_TIMEOUT) as r:
            total = int(r.headers.get("Content-Length") or asset.get("size") or 0)
            if total > _MAX_ASSET_BYTES:
                raise ValueError(f"资产体积异常（{total} 字节）")
            _set(phase="downloading", total=total, downloaded=0, path=None,
                 sha256=None, sha256_verified=False)
            with open(part, "wb") as f:
                while True:
                    if _cancel.is_set():
                        raise InterruptedError("已取消")
                    chunk = r.read(_CHUNK)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
                    if got > _MAX_ASSET_BYTES:
                        raise ValueError("下载超出体积上限")
                    _set(downloaded=got)
        _set(phase="verifying")
        declared = int(asset.get("size") or 0)
        if declared and got != declared:
            raise ValueError(f"体积不符：期望 {declared}，实得 {got}")
        # 魔数：下到一页 HTML 错误页而不是二进制，是网关/登录墙最常见的表现。
        head = part.read_bytes()[:2] if part.stat().st_size >= 2 else b""
        want_magic = b"MZ" if asset["name"].lower().endswith(".exe") else b"PK"
        if head != want_magic:
            raise ValueError(f"文件头不对（{head!r}）——多半下到了错误页而不是产物")
        digest = h.hexdigest()
        if expect and digest != expect:
            raise ValueError(f"SHA-256 不符：release 声明 {expect[:16]}…，实得 {digest[:16]}…")
        part.replace(dest)                       # 校验通过才改名成正式文件
        _set(phase="ready", path=str(dest), sha256=digest,
             sha256_verified=bool(expect), error=None)
        log.info("更新包就绪：%s（sha256=%s，校验和比对=%s）",
                 dest, digest[:16], bool(expect))
    except Exception as e:                       # noqa: BLE001
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        msg = "已取消" if isinstance(e, InterruptedError) else str(e)
        log.warning("下载更新失败：%s", msg)
        _set(phase="idle" if isinstance(e, InterruptedError) else "error",
             error=None if isinstance(e, InterruptedError) else msg,
             downloaded=0, path=None)


def start_download(version: str) -> dict:
    """启动下载（立即返回，进度走 `/api/update/status`）。

    **单 flight，在锁内占位。** 260809 事故的根子：旧版先查 phase 再放线程，
    而 phase 要等线程连上 GitHub 才变 downloading——从点击到那一步隔着
    校验和拉取 + connect（走代理数秒），窗口内每次重复点击都通过查重再放一个
    线程（用户一次会话放出 13 个）。现在 phase 在锁内先变 `starting`，
    重复调用拿到 `already_running: true`——那不是错误，前端据此把进度条
    接回正在跑的那个任务。
    """
    global _thread
    with _lock:
        asset = _state.get("asset")
        if not asset:
            return {"ok": False, "error": "还没有可下载的资产，先调 /api/update/check"}
        if _state["phase"] in _ACTIVE_PHASES:
            return {"ok": False, "already_running": True, "phase": _state["phase"],
                    "error": f"已有任务在跑（{_state['phase']}）"}
        _state.update(phase="starting", error=None, downloaded=0, total=0,
                      path=None, sha256=None, sha256_verified=False)
    _cancel.clear()
    _thread = threading.Thread(target=_download, args=(version, asset),
                               daemon=True, name="ccwa-update-download")
    _thread.start()
    return {"ok": True}


def cancel() -> dict:
    _cancel.set()
    return {"ok": True}


def status(version: str) -> dict:
    st = _snapshot()
    st.update({"ok": True, "current": version, "releases_url": RELEASES_PAGE,
               "updates_dir": str(UPDATES_DIR), **_capability(st.get("asset"))})
    return st


def open_releases_page() -> dict:
    """在系统浏览器里打开发布页。**没有入参**——地址是本模块硬编码的那一个常量。

    做成端点而不是让前端 `window.open`：webview 里 `window.open` 打不开外部浏览器。
    做成无参而不是"打开某个 URL"：那就成了一个能被任意页面调用的"用系统浏览器打开任意地址"
    的本机接口（不变量 10 第 1 条的同一条理由）。
    """
    import webbrowser
    try:
        if not webbrowser.open(RELEASES_PAGE) and sys.platform == "win32":
            os.startfile(RELEASES_PAGE)          # noqa: S606 —— 常量地址，无用户输入
        return {"ok": True, "url": RELEASES_PAGE}
    except Exception as e:                       # noqa: BLE001
        log.warning("打开发布页失败：%s", e)
        return {"ok": False, "error": str(e), "url": RELEASES_PAGE}


# ===== 替换 =====

def _reveal(path: Path) -> None:
    """在文件管理器里指出这个文件。失败不致命——路径已经告诉用户了。"""
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", str(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
    except Exception:                            # noqa: BLE001
        log.warning("打开所在文件夹失败：%s", path)


def _extract_update(src: Path, out: Path) -> None:
    """解压更新包到 out。macOS 必须用 ditto，与 CI 打包（`ditto -c -k --sequesterRsrc`，
    release.yml）对称：.app 里 30+ 个框架符号链接（Resources/Python、libssl.3.dylib、
    Python.framework 等）只有 ditto 能原样还原——Python zipfile 会把符号链接解成
    内容为路径文本的普通文件，解出的 .app 双击即死（dyld 断链 + 签名失效，260919 实测）。

    **ditto 失败不做 zipfile 回落**（模块头部第 3 条同形：默默降级比不做更糟）——
    回落解出的是已知损坏的 .app，被用户拿去覆盖好版本，比一句诚实的报错更糟，
    异常直接抛给 apply 的 unpack_failed 分支。非 win32 非 darwin 的假想平台没有
    ditto，维持 zipfile（与旧版行为一致）。
    """
    out.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        r = subprocess.run(["ditto", "-x", "-k", str(src), str(out)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"ditto 退出 {r.returncode}：{(r.stderr or '').strip()[:200]}")
    else:
        shutil.unpack_archive(str(src), str(out))


def swap_in_place(new_file: Path, cur: Path) -> Path:
    """把 `new_file` 换成 `cur`，返回旧文件被改名后的路径。**纯文件操作，可单独测**。

    正在运行的 exe 不能被写、也不能被删，但**可以被改名**——Windows 就地更新靠的就是这条。
    三步的顺序是为了让每一步失败时都能全身而退：

      1. 复制到同目录的 `<name>.new`  ← 还没动过任何在用的文件；无写权限就在这里失败
      2. `os.replace(cur, cur+.old)`  ← 同目录、原子
      3. `os.replace(staging, cur)`   ← 同目录、原子；失败就把 .old 换回去

    第 1 步必须落在**同一个目录**：更新包下在 `~/.cc-wire-analyzer/`，而 exe 可能在另一个盘，
    跨卷的 `os.replace` 直接 EXDEV，而跨卷的 move 是"复制+删除"、不原子。
    """
    staging = cur.with_name(cur.name + STAGING_SUFFIX)
    old = cur.with_name(cur.name + OLD_SUFFIX)
    staging.unlink(missing_ok=True)
    try:
        old.unlink(missing_ok=True)              # 上一次更新留下的，能删就删
    except OSError:
        pass
    shutil.copy2(new_file, staging)
    try:
        os.replace(cur, old)
    except OSError:
        staging.unlink(missing_ok=True)
        raise
    try:
        os.replace(staging, cur)
    except OSError:
        os.replace(old, cur)                     # 回滚：原封不动地放回去
        staging.unlink(missing_ok=True)
        raise
    return old


def _swap_bundle(new_dir: Path, cur: Path) -> Path:
    """把新 bundle 目录换到 cur 的位置，返回旧 bundle 改名后的路径。**纯文件操作，可单独测**。

    与 Windows 的 swap_in_place 同构——macOS 同样"运行中的文件不能覆盖、但整个
    bundle 目录能被改名"（进程的页已映射，改目录名不动 inode）：

      1. 新 bundle 先落到 cur 同目录的 `<name>.new` ← 还没动过在用的东西，无写权限
         就在这里失败。同卷直接改名零拷贝；跨卷（更新目录与安装位置不在一块盘）
         EXDEV 时用 `copytree(symlinks=True)` 复制——**symlinks=True 是铁的**：
         框架符号链接被跟随复制会破坏 ad-hoc 签名（260919 zipfile 事故同族）。
      2. `os.replace(cur, cur+.old)`  ← 同目录、原子
      3. `os.replace(staging, cur)`   ← 同目录、原子；失败把 .old 换回去全身而退
    """
    staging = cur.with_name(cur.name + STAGING_SUFFIX)
    old = cur.with_name(cur.name + OLD_SUFFIX)
    shutil.rmtree(staging, ignore_errors=True)
    try:
        shutil.rmtree(old)                        # 上一次更新留下的，能删就删
    except OSError:
        pass
    try:
        os.replace(new_dir, staging)              # 同卷：改名即达
    except OSError:
        shutil.copytree(new_dir, staging, symlinks=True)
    try:
        os.replace(cur, old)
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    try:
        os.replace(staging, cur)
    except OSError:
        os.replace(old, cur)                      # 回滚：原封不动地放回去
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return old


def cleanup_leftovers() -> int:
    """启动时清掉上次更新留下的 `*.old` / `*.new`。删不掉就下次再说，绝不报错。"""
    n = 0
    cur = current_exe()
    if cur:
        for p in (cur.with_name(cur.name + OLD_SUFFIX), cur.with_name(cur.name + STAGING_SUFFIX)):
            try:
                if p.exists():
                    p.unlink()
                    n += 1
            except OSError:
                log.info("残留文件暂时删不掉（多半仍被占用），下次启动再试：%s", p)
    bundle = current_bundle()                    # macOS：残留是整个 bundle 目录，rmtree
    if bundle:
        for p in (bundle.with_name(bundle.name + OLD_SUFFIX),
                  bundle.with_name(bundle.name + STAGING_SUFFIX)):
            try:
                if p.exists():
                    shutil.rmtree(p)
                    n += 1
            except OSError:
                log.info("残留 bundle 暂时删不掉（多半仍被占用），下次启动再试：%s", p)
    return n


def preflight(is_recording: bool) -> tuple[bool, str]:
    """替换前的三道门。返回 `(能不能替换, 原因码)`，原因码由前端翻译成三语。"""
    st = _snapshot()
    if st["phase"] != "ready" or not st.get("path"):
        return False, "not_ready"
    if not is_frozen():
        return False, "source"          # 源码模式：该 git pull，不该覆盖文件
    if is_recording:
        # **不代劳停止**：停代理会写用户的 settings.json，是有副作用的动作，
        # 不该由"我想升级"这个意图顺带触发（同不变量 8「不提供自动修复」的思路）。
        return False, "recording"
    if not Path(st["path"]).exists():
        return False, "file_gone"
    return True, ""


def apply(is_recording: bool, restore_fn) -> dict:
    """执行替换。Windows 就地换 + 重启；macOS 认得出 .app 时换整个目录并重启，认不出才解压后指路。

    `restore_fn` 由调用方给（`app.py` 传一个"恢复 settings.json"的回调）——
    它只做恢复，不做退出；退出由 `_relaunch` 在恢复之后管，确保顺序是
    恢复 → 拉新进程 → 退出（见 `_relaunch` 的注释为什么不能反过来）。
    """
    ok, why = preflight(is_recording)
    if not ok:
        return {"ok": False, "reason": why}
    st = _snapshot()
    src = Path(st["path"])
    if sys.platform != "win32":
        # macOS：ditto 解压（260919）→ 能解析出 bundle 就就地换 + 拉新退出；
        # 换不动（无写权限等）如实给原因码并回落 Finder 指路——指给用户的是解压好的
        # .app 而不是 zip，直接拖就行。**先解压再判断**：解压失败连指路的本钱都没有。
        try:
            out = UPDATES_DIR / "extracted"
            shutil.rmtree(out, ignore_errors=True)
            _extract_update(src, out)
        except Exception as e:                   # noqa: BLE001
            log.warning("解压更新包失败：%s", e)
            return {"ok": False, "reason": "unpack_failed", "error": str(e),
                    "path": str(src)}
        app = next((p for p in out.glob("*.app")), None)
        if app is None:                          # 旧版这里指路 extracted/ 目录并报成功
            log.warning("更新包里没有 .app：%s", src)
            return {"ok": False, "reason": "unpack_failed",
                    "error": "no .app in archive", "path": str(src)}
        bundle = current_bundle()
        if bundle is None:                       # 裸二进制等非 .app 布局：维持旧版行为
            _reveal(app)
            return {"ok": True, "in_place": False, "path": str(app), "restart": False}
        _set(phase="applying")
        try:
            old = _swap_bundle(app, bundle)
        except OSError as e:
            log.warning("就地替换失败（%s）：%s", bundle, e)
            _set(phase="ready", error=str(e))
            _reveal(app)
            return {"ok": False, "reason": "not_writable", "error": str(e),
                    "path": str(app)}
        log.info("已替换 bundle：%s（旧版留在 %s，下次启动清理）", bundle, old.name)
        _set(phase="idle", has_update=False, path=None, latest=None, asset=None)
        threading.Timer(1.0, _relaunch, args=(current_exe(), restore_fn)).start()
        return {"ok": True, "in_place": True, "restart": True, "path": str(bundle)}
    cur = current_exe()
    assert cur is not None                        # preflight 已确认冻结态
    _set(phase="applying")
    try:
        old = swap_in_place(src, cur)
    except OSError as e:
        # 最常见：装在 Program Files 之类没有写权限的地方。回落成"下好了，你自己换"——
        # 这时把文件夹打开，比只给一句错误有用。
        log.warning("就地替换失败（%s）：%s", cur, e)
        _set(phase="ready", error=str(e))
        _reveal(src)
        return {"ok": False, "reason": "not_writable", "error": str(e), "path": str(src)}
    log.info("已替换产物：%s（旧版留在 %s，下次启动清理）", cur, old.name)
    _set(phase="idle", has_update=False, path=None, latest=None, asset=None)
    threading.Timer(1.0, _relaunch, args=(cur, restore_fn)).start()
    return {"ok": True, "in_place": True, "restart": True, "path": str(cur)}


# PyInstaller onefile 引导器留在环境里的私有变量。**拉新进程前必须剥掉**，见 _child_env。
# `_PYI_*` 是 6.x 的名字（本机 6.21 的 runw.exe 里就这几个），`_MEIPASS2` 是 5.x 及更早的，
# 一起剥——将来换引导器版本不至于又漏一个。
_PYI_ENV_PREFIX = "_PYI_"
_PYI_ENV_LEGACY = ("_MEIPASS2",)


def _child_env() -> dict:
    """给新实例用的环境：**剥掉 PyInstaller 引导器的私有变量，其余原样保留**。

    为什么非剥不可（260827 用户实测，run.log 里有完整现场）：onefile 的引导器靠
    `_PYI_PARENT_PROCESS_LEVEL` / `_PYI_APPLICATION_HOME_DIR` 判断"我是不是已经解压过的子进程"。
    `Popen` 默认继承整份环境 → 新 exe 的引导器认定自己是子进程，**跳过解压，把 `sys._MEIPASS`
    指向旧进程那个正在被删的临时目录**。于是出现一个很难自己想明白的错位：

      · Python 代码来自**新 exe**（PYZ 从 `_PYI_ARCHIVE_FILE` 指的那个路径读，而那个路径
        刚好已经被换成新的）→ 版本号显示是新的；
      · 数据文件（templates/、static/、字体）来自**旧解压目录**，而旧引导器正在退出时删它
        → 界面还是旧的 index.html，静态资源一半 404/500。

    用户看到的就是"版本号变过来了，实际还是老版本，得关掉重开"。**症状会飘**——它和旧引导器
    的删除是赛跑，删到哪儿就缺哪些文件，所以不能靠"再试一次"来判断修没修好。

    只剥这几个键、不做白名单：PATH / TEMP / 代理设置这些新实例照样要用，
    连坐剥掉会引出一批新问题。
    """
    return {k: v for k, v in os.environ.items()
            if not k.startswith(_PYI_ENV_PREFIX) and k not in _PYI_ENV_LEGACY}


def _darwin_relaunch_cmd(extra_args: list[str]) -> list[str] | None:
    """darwin 且能解析出 .app bundle 时，构造经 LaunchServices 的重启命令。

    直启内层二进制（Popen）绕过 LaunchServices：进程不激活、窗口不置前、
    Dock 图标是白框（260919 真机实测，换版本身全对、坏在这最后一厘米）。
    `open -n` 走系统启动，图标与激活是默认行为。`--env` 显式传隔离变量——
    launchd 会剥继承环境（当初选 Popen 的顾虑由它解掉；真用户流程本无变量
    要传，此路径为测试隔离服务）。`--args` 转发子命令，serve 模式的重启
    E2E 仍可测。解析不出 bundle（裸二进制布局）返回 None，调用方回落 Popen。
    """
    bundle = current_bundle()
    if bundle is None:
        return None
    cmd = ["open", "-n", str(bundle)]
    for k in ("CCWA_HOME", "CCWA_CLAUDE_SETTINGS"):
        if os.environ.get(k):
            cmd += ["--env", f"{k}={os.environ[k]}"]
    if extra_args:
        cmd += ["--args"] + extra_args
    return cmd


def _relaunch(exe: Path, restore_fn) -> None:
    """**先恢复 settings.json → 再拉新进程 → 再退出**。顺序确定性保证。

    为什么不能反过来（先 Popen 再恢复）：serve 模式的新进程启动时会自动
    `begin_recording()` patch settings.json。如果旧进程的 restore 跑在新进程的
    patch 之后，会**撤销新进程刚做的 patch**——新进程以为自己在录，实际没在录。
    实际上几乎撞不到（新进程冷启动 1~2 秒、restore 微秒级），但"会动用户 exe"
    的路径不能靠时序假设，要靠顺序保证（不变量 10「替换可回滚」的同一条思路）。

    `restore_fn` 只做恢复（+ logging.shutdown），**不做 os._exit**——退出由本函数管，
    确保顺序是：恢复完 → Popen → exit，三步在同一线程内顺序执行。

    延迟 1 秒启动（Timer）是为了让 `/api/update/apply` 的响应先回到界面——否则
    用户只看到窗口消失，分不清是"更新中"还是"崩了"。

    onefile 的 `_MEIPASS` 临时目录会因 `os._exit` 残留（bootloader 的清理跑在
    atexit 里，os._exit 跳过它）。这不是 apply 引入的问题——desktop.py 正常退出
    也走 os._exit。PyInstaller bootloader 下次启动时会扫描并清掉这些残留目录。
    """
    restore_fn()
    argv = [str(exe)] + [a for a in sys.argv[1:] if a not in ("--update-applied",)]
    try:
        cmd = _darwin_relaunch_cmd(argv[1:]) if sys.platform == "darwin" else None
        if cmd is not None:
            # darwin：经 LaunchServices 拉起（窗口置前、Dock 图标正常，260919）。
            # env 由 open --env 显式带（launchd 会剥继承环境），不走 _child_env。
            subprocess.Popen(cmd)
        else:
            kwargs = {}
            if sys.platform == "win32":
                # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP：新实例不做本进程的子进程，
                # 我们退出时不会连带它。
                kwargs["creationflags"] = 0x00000008 | 0x00000200
            # env 必须显式给（见 _child_env）：继承整份环境会让新 exe 复用旧的解压目录。
            subprocess.Popen(argv, close_fds=True, env=_child_env(), **kwargs)
    except Exception as e:                        # noqa: BLE001
        log.error("新版本拉起失败（旧版已被改名，用户需手动启动 %s）：%s", exe, e)
    os._exit(0)


def self_check() -> list[tuple[str, bool]]:
    """给 `update_selftest.py` 用的纯函数抽查（不联网）。"""
    checks = [
        ("版本比较：新 > 旧", cmp_version("0.5.0", "0.4.11") > 0),
        ("版本比较：0.4.11 > 0.4.9（不是字符串序）", cmp_version("0.4.11", "0.4.9") > 0),
        ("版本比较：相等", cmp_version("0.4.9", "0.4.9") == 0),
        ("版本比较：预发布后缀不参与", cmp_version("0.5.0-rc1", "0.5.0") == 0),
    ]
    return checks
