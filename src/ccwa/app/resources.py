# feature_ids: APP-03, NFR-02, NFR-04
"""Load version and inspect actual dependencies only at explicit startup."""
import ast
from dataclasses import dataclass
from pathlib import Path
import platform
import sqlite3

from ccwa.core.errors import AppError


@dataclass(frozen=True)
class Resources:
    version: str
    python_version: str
    sqlite_version: str


def load_resources(version_file: Path) -> Resources:
    version = "dev"
    try:
        source = version_file.read_text(encoding="utf-8")
    except FileNotFoundError:
        source = ""
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "VERSION" for t in node.targets):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                version = node.value.value
    if sqlite3.sqlite_version_info < (3, 51, 3):
        raise AppError("storage_unavailable", message="SQLite 3.51.3 or newer is required",
                       details={"sqlite_version": sqlite3.sqlite_version})
    return Resources(version, platform.python_version(), sqlite3.sqlite_version)
