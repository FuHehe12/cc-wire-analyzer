"""Render the icon master src/static/icons/app.png from tools/build/app_icon.html.

Run from any directory: uv run tools/build/render_icon.py
Only needed after changing the icon artwork; then run export_icons.py to derive
platform resources. Uses a local Chromium-based browser in headless mode; set
CCWA_BROWSER to its executable if it is not found automatically.
"""
import base64
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "tools" / "build" / "app_icon.html"
MASTER = ROOT / "src" / "static" / "icons" / "app.png"

_CANDIDATES = {
    "win32": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    "darwin": [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ],
}


def _browser() -> str:
    if os.environ.get("CCWA_BROWSER"):
        return os.environ["CCWA_BROWSER"]
    for path in _CANDIDATES.get(sys.platform, []):
        if Path(path).exists():
            return path
    for name in ("msedge", "google-chrome", "chromium", "chromium-browser", "chrome"):
        if found := shutil.which(name):
            return found
    raise SystemExit("No Chromium-based browser found; set CCWA_BROWSER to its executable")


def main() -> None:
    # 独立的临时用户目录：不碰本机已开着的浏览器配置，也不受它影响
    with tempfile.TemporaryDirectory() as profile:
        dom = subprocess.run(
            [_browser(), "--headless=new", "--disable-gpu", f"--user-data-dir={profile}",
             "--virtual-time-budget=10000", "--dump-dom", SOURCE.as_uri()],
            capture_output=True, text=True, encoding="utf-8", timeout=120, check=True,
        ).stdout
    match = re.search(r'<pre id="png">data:image/png;base64,([A-Za-z0-9+/=]+)</pre>', dom)
    if not match:
        raise SystemExit("The icon page did not produce a PNG; open it in a browser to check for errors")
    MASTER.write_bytes(base64.b64decode(match.group(1)))
    print(f"Rendered {MASTER.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
