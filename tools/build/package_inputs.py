"""Shared 0.5 runtime payload for both native PyInstaller specifications."""
from pathlib import Path

DATA_FILES = [("src/templates/v05", "templates/v05"), ("src/static/v05", "static/v05"),
    ("src/static/fonts", "static/fonts"), ("src/static/icons", "static/icons"),
    ("src/ccwa/app/dsh_inspect.mjs", "ccwa/app")]
HIDDEN_IMPORTS = ["brotli", "zstandard", "sqlite3", "regex", "regex._regex"]


def entry_script(options):
    if not options:
        return "src/main.py"
    if options == ["--isolated-test"]:
        return "tools/build/isolated_main.py"
    raise SystemExit("Unknown package entry option")


def payload(root):
    from PyInstaller.utils.hooks import collect_submodules, copy_metadata, collect_data_files
    root = Path(root)
    data = [(str(root/source), destination) for source, destination in DATA_FILES]
    # Runtime and PE/plist versions use the same tag-derived file. Local builds
    # without this file identify themselves as dev, never a released version.
    if (root/"src/_version.py").is_file():
        data.append((str(root/"src/_version.py"), "."))
    for package in ("aiohttp", "httpx", "jsonschema", "referencing", "pywebview", "zstandard", "brotli", "certifi", "tzdata", "regex"):
        data.extend(copy_metadata(package))
    data.extend(collect_data_files("tzdata"))
    data.extend(collect_data_files("certifi"))
    hidden = collect_submodules("ccwa") + HIDDEN_IMPORTS
    return data, hidden
