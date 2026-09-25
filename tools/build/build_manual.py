"""Build the local standalone manual and portable exports from repository sources.

Run: .venv/Scripts/python.exe tools/build/build_manual.py
"""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]

def main():
    if sys.version_info < (3, 12):
        raise SystemExit('Manual build requires Python 3.12+; use the project virtual environment.')
    subprocess.run([sys.executable, str(ROOT / 'tools/build/manual/build_product.py')], cwd=ROOT, check=True)
    # 成品就留在 build/manual：说明书只在本机看，不随 Release 发布，也不打进程序，
    # dist/ 只放要发出去的东西（issue 260925_说明书只放build）。
    print(f'Local manual: {ROOT / "build/manual/index.html"}')

if __name__ == '__main__':
    main()
