# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 打包脚本：pywebview + aiohttp 0.5 桌面应用
# 用法（项目根目录）：uv run pyinstaller build.spec
# 产出 dist/cc-wire-analyzer.exe（单文件，noconsole）

import os
import sys

from PyInstaller.utils.hooks import collect_submodules

# 版本资源：exe「属性 → 详细信息」显示版本号。版本真源是 git tag（CI 打包前生成
# src/_version.py）；两份 spec 共用 tools/build/version_res.py，不各写一份。
sys.path.insert(0, os.path.join(SPECPATH, 'tools', 'build'))
from version_res import windows_version_info  # noqa: E402

# 打包资源与 hiddenimports 清单统一由 tools/build/package_inputs.py 提供。
from package_inputs import payload, entry_script

datas, hiddenimports = payload(SPECPATH)
hiddenimports += collect_submodules('webview.platforms.edgechromium')


a = Analysis(
    [entry_script(sys.argv[1:])],
    pathex=['src'],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='cc-wire-analyzer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,   # --noconsole：不弹黑色控制台窗口
    icon='src/static/icons/app.ico',
    # 版本号真源是 git tag（CI 打包前生成 src/_version.py），这里把它刻进 PE 资源；
    # 本地无 _version.py 时刻 0.0.0/"dev"。
    version=windows_version_info(),
)
