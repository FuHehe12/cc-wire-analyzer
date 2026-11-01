"""Prepare a new Windows trial folder from an existing executable; never builds or installs."""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from ccwa.app.settings import defaults


LAUNCHER = r'''$ErrorActionPreference = 'Stop'
$trialRoot = [IO.Path]::GetFullPath($PSScriptRoot)
$executable = Join-Path $trialRoot 'ccwa-trial.exe'
$runtime = Join-Path $trialRoot 'runtime'
$data = Join-Path $runtime 'data'
$discovery = Join-Path $runtime 'discovery'
$settings = Join-Path $data 'settings.json'
$seed = Join-Path $trialRoot 'settings.seed.json'

# A moved trial folder still owns only its runtime subtree. Refuse redirections.
foreach ($path in @($trialRoot, $runtime, $data, $discovery, $settings)) {
    if (Test-Path -LiteralPath $path) {
        $item = Get-Item -LiteralPath $path -Force
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Trial runtime must not contain a junction or symbolic link: $path"
        }
    }
}
if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw 'The trial executable is missing.'
}
foreach ($path in @($runtime, $data, $discovery)) {
    [IO.Directory]::CreateDirectory($path) | Out-Null
}
if (-not (Test-Path -LiteralPath $settings)) {
    # CreateNew also prevents a concurrent first launch from overwriting settings.
    $bytes = [IO.File]::ReadAllBytes($seed)
    $stream = [IO.File]::Open($settings, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
}
Write-Host "Trial recording data: $data"
Write-Host 'Existing client settings are read to preserve models and authentication.'
Write-Host 'Normal per-launch connection does not change global client settings.'
$previousData = [Environment]::GetEnvironmentVariable('CCWA_V05_HOME', 'Process')
$previousDiscovery = [Environment]::GetEnvironmentVariable('CCWA_V05_DISCOVERY_HOME', 'Process')
try {
    [Environment]::SetEnvironmentVariable('CCWA_V05_HOME', $data, 'Process')
    [Environment]::SetEnvironmentVariable('CCWA_V05_DISCOVERY_HOME', $discovery, 'Process')
    & $executable
    $result = $LASTEXITCODE
} finally {
    [Environment]::SetEnvironmentVariable('CCWA_V05_HOME', $previousData, 'Process')
    [Environment]::SetEnvironmentVariable('CCWA_V05_DISCOVERY_HOME', $previousDiscovery, 'Process')
}
if ($null -ne $result) { exit $result }
'''

DOUBLE_CLICK = '@echo off\r\nsetlocal\r\npowershell.exe -NoLogo -NoProfile -File "%~dp0Start-Trial.ps1"\r\nif errorlevel 1 pause\r\n'


def embedded_version(executable: Path) -> str:
    """Read the PE ProductVersion; neither launch the app nor guess from its name."""
    if os.name != "nt":
        raise RuntimeError("Windows is required to read the executable version resource")
    from ctypes import wintypes
    library = ctypes.WinDLL("version", use_last_error=True)
    library.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    library.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    library.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    library.GetFileVersionInfoW.restype = wintypes.BOOL
    library.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    library.VerQueryValueW.restype = wintypes.BOOL
    ignored = wintypes.DWORD()
    size = library.GetFileVersionInfoSizeW(str(executable), ctypes.byref(ignored))
    if not size:
        raise ValueError("Executable has no readable version resource")
    buffer = ctypes.create_string_buffer(size)
    if not library.GetFileVersionInfoW(str(executable), 0, size, buffer):
        raise ctypes.WinError(ctypes.get_last_error())
    pointer, length = ctypes.c_void_p(), wintypes.UINT()
    if not library.VerQueryValueW(buffer, "\\VarFileInfo\\Translation", ctypes.byref(pointer), ctypes.byref(length)):
        raise ValueError("Executable version resource has no language table")
    translations = ctypes.cast(pointer, ctypes.POINTER(wintypes.WORD))
    for index in range(length.value // 4):
        language, codepage = translations[index * 2], translations[index * 2 + 1]
        key = f"\\StringFileInfo\\{language:04x}{codepage:04x}\\ProductVersion"
        value, chars = ctypes.c_void_p(), wintypes.UINT()
        if library.VerQueryValueW(buffer, key, ctypes.byref(value), ctypes.byref(chars)):
            version = ctypes.wstring_at(value).strip()
            if version:
                return version
    raise ValueError("Executable has no ProductVersion; refusing to invent a version")


def git_state():
    def read(*args):
        result = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=ROOT,
            capture_output=True, text=True, encoding="utf-8", timeout=10)
        if result.returncode:
            raise RuntimeError("Cannot identify the source workspace Git state")
        return result.stdout.strip()
    status = read("status", "--porcelain=v1", "--untracked-files=normal")
    return {"head": read("rev-parse", "HEAD"), "describe": read("describe", "--tags", "--always", "--dirty"),
            "dirty": bool(status), "changes": status.splitlines(),
            "meaning": "workspace at preparation time; not proof of the executable build inputs"}


def prepare(executable: Path, output: Path):
    executable, output = executable.resolve(), output.absolute()
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Output must be a new directory: {output}")
    if not executable.is_file() or executable.suffix.lower() != ".exe":
        raise ValueError("Input must be an existing Windows .exe file")
    version, git = embedded_version(executable), git_state()
    seed = defaults()
    seed["retention"]["retention_days"] = 0
    with executable.open("rb") as source:
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
    manifest = {"format": 1, "prepared_at": datetime.now(timezone.utc).isoformat(),
        "source_executable": str(executable), "source_mtime": datetime.fromtimestamp(executable.stat().st_mtime, timezone.utc).isoformat(),
        "executable": "ccwa-trial.exe", "version": version, "version_source": "PE ProductVersion",
        "sha256": checksum, "git": git,
        "data_directory": "runtime/data", "discovery_directory": "runtime/discovery",
        "initial_retention_days": 0, "existing_settings": "preserved",
        "client_configuration": "existing settings read; normal per-launch connection does not change global settings",
        "acceptance": "trial folder preparation only; package smoke and native window acceptance are separate"}
    output.mkdir(parents=True, exist_ok=False)
    shutil.copy2(executable, output / "ccwa-trial.exe")
    with (output / "ccwa-trial.exe").open("rb") as copied:
        if hashlib.file_digest(copied, "sha256").hexdigest() != manifest["sha256"]:
            raise OSError("Copied executable checksum differs; incomplete output retained for inspection")
    (output / "settings.seed.json").write_text(json.dumps(seed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "Start-Trial.ps1").write_text(LAUNCHER, encoding="utf-8-sig")
    (output / "Start-Trial.cmd").write_bytes(DOUBLE_CLICK.encode("ascii"))
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="New folder; existing targets are refused")
    args = parser.parse_args(argv)
    try:
        manifest = prepare(args.executable, args.output)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"prepare_trial: {error}\n")
    print(json.dumps({"output": str(args.output.resolve()), "version": manifest["version"],
        "sha256": manifest["sha256"], "start": str(args.output.resolve() / "Start-Trial.cmd")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
