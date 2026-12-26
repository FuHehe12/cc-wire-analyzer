"""Entry bundled only in local test packages, including copied update helpers."""
import os
from pathlib import Path
import stat
import sys
import tempfile

from ccwa.app.config import load_config
from ccwa.core.errors import AppError


REQUIRED = ("CCWA_V05_HOME", "CCWA_V05_DISCOVERY_HOME", "CCWA_V05_CLAUDE_SETTINGS",
            "CCWA_V05_OPENCODE_CONFIG", "CCWA_V05_DSH_CONFIG")


def _child(base, path):
    # Reject redirections before resolving them could inspect a non-test target.
    parts = path.relative_to(base).parts
    if not parts or ".." in parts:
        raise ValueError
    current = base
    for part in parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or (
                os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError


def _prepare(argv):
    root = Path(os.environ["CCWA_V05_TEST_ROOT"])
    paths = {name: Path(os.environ[name]) for name in REQUIRED}
    if not root.is_absolute() or not all(path.is_absolute() for path in paths.values()):
        raise ValueError
    temp = Path(tempfile.gettempdir()).resolve(strict=True)
    _child(temp, root)
    if not root.is_dir():
        raise ValueError
    # LaunchServices may forward just the CCWA_V05_* values to a new GUI.
    user = root / "user"
    defaults = {
        "HOME": user, "USERPROFILE": user, "APPDATA": user / "AppData/Roaming",
        "LOCALAPPDATA": user / "AppData/Local", "XDG_CONFIG_HOME": user / ".config",
        "XDG_DATA_HOME": user / ".local/share", "CCWA_HOME": root / "v04",
        "CCWA_V04_HOME": root / "v04", "CLAUDE_CONFIG_DIR": paths["CCWA_V05_CLAUDE_SETTINGS"].parent,
        "OPENCODE_CONFIG": paths["CCWA_V05_OPENCODE_CONFIG"], "DSH_HOME": paths["CCWA_V05_DSH_CONFIG"].parent,
    }
    for path in (*paths.values(), user / ".cc-wire-analyzer"):
        _child(root, path)
    for path in set(defaults.values()) - {root}:
        _child(root, path)
    values = {key: str(path) for key, path in (paths | defaults).items()}
    load_config(values, user_home=user, temp_home=temp, test_mode=True, test_root=str(root))
    if argv[:1] == ["serve"]:
        for i, option in enumerate(argv):
            if option == "--test-root" and (i+1 == len(argv) or Path(argv[i+1]) != root):
                raise ValueError
            if option.startswith("--test-root=") and Path(option.split("=", 1)[1]) != root:
                raise ValueError
        argv = [*argv, "--test-mode", "--test-root", str(root)]
    os.environ.update(values)
    return argv


def run():
    try:
        args = _prepare(sys.argv[1:])
    except (AppError, KeyError, OSError, RuntimeError, ValueError):
        if sys.stderr is not None:
            print("Isolated test package requires a valid temporary test environment.", file=sys.stderr)
        return 2
    from ccwa.entry import main
    return main(args)


if __name__ == "__main__":
    raise SystemExit(run())
