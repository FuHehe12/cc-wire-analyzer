"""Fresh-process import guard. Product imports must not touch the runtime.

Source/dependency resource reads through the import loader are allowed. Direct
business reads, even reads of .py files, remain forbidden. Record violations
before raising so a product's broad except cannot turn the guard into a pass.
"""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading


def main():
    source = Path(sys.argv[1]).resolve()
    reverse = sys.argv[2] == "reverse"
    package = source / "ccwa"
    modules = []
    for path in package.rglob("*.py"):
        relative = path.relative_to(source).with_suffix("")
        parts = relative.parts[:-1] if relative.name == "__init__" else relative.parts
        modules.append(".".join(parts))
    assert modules, "No ccwa modules were found; empty import coverage is not a pass"
    prefix = str(package).replace("\\", "/").casefold() + "/"
    violations = []
    original_threads = set(threading.enumerate())

    def is_business_call():
        frame = sys._getframe(1)
        while frame:
            filename = frame.f_code.co_filename.replace("\\", "/").casefold()
            if filename.startswith(prefix):
                return True
            # Dependency import hooks may read their own resources/environment.
            # A direct ccwa open/getenv has no intervening import loader frame.
            if "importlib._bootstrap" in filename:
                return False
            frame = frame.f_back
        return False

    def reject(operation):
        violations.append(operation)
        raise RuntimeError("import side effect: " + operation)

    def audit(event, args):
        blocked = event in {"open", "os.mkdir", "os.remove", "os.rename", "os.rmdir",
                            "os.chdir", "subprocess.Popen", "socket.bind", "socket.connect"}
        if blocked and is_business_call():
            reject(event)

    old_getitem = os._Environ.__getitem__

    def getitem(self, key):
        if is_business_call():
            reject("environment read: " + str(key))
        return old_getitem(self, key)

    old_start = threading.Thread.start

    def start(self, *args, **kwargs):
        if is_business_call():
            reject("thread.start")
        return old_start(self, *args, **kwargs)

    sys.addaudithook(audit)
    os._Environ.__getitem__ = getitem
    threading.Thread.start = start
    try:
        for name in sorted(set(modules), reverse=reverse):
            importlib.import_module(name)
            importlib.import_module(name)
        assert not any(name == "src.ccwa" or name.startswith("src.ccwa.") for name in sys.modules)
        assert set(threading.enumerate()) == original_threads, "Import left a running thread"
        assert not violations, violations
    finally:
        os._Environ.__getitem__ = old_getitem
        threading.Thread.start = old_start
    print(json.dumps({"modules": sorted(set(modules)), "order": sys.argv[2], "violations": violations}))


if __name__ == "__main__":
    main()
