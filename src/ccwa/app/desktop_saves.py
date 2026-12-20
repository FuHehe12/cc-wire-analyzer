# feature_ids: APP-02, REC-07, NFR-07
"""Bounded native download sinks; only a native dialog can select a path."""
import base64
import binascii
import hashlib
import os
from pathlib import Path
import re
import tempfile
import threading
from uuid import uuid4

from ccwa.core.errors import AppError


def stamp(path):
    try:
        value = path.stat()
        return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns
    except FileNotFoundError:
        return None


class NativeSaves:
    def __init__(self, trusted, choose):
        self.trusted, self.choose = trusted, choose
        self.sinks = {}
        self.lock = threading.RLock()

    def check(self):
        if not self.trusted():
            raise AppError("origin_denied")

    def begin(self, args):
        self.check()
        name = args.get("filename") if type(args) is dict else None
        if not isinstance(name, str) or not 1 <= len(name) <= 256 or name in (".", "..") or re.search(r'[\\/:<>"|?*\x00-\x1f]', name):
            raise AppError("bad_parameter", details={"field": "filename"})
        with self.lock:
            if len(self.sinks) >= 4:
                raise AppError("busy")
            selected = self.choose(name)
            if not selected:
                return None
            self.check()  # Navigation can occur while the native dialog is open.
            target = Path(selected)
            if not target.is_absolute() or not target.parent.is_dir() or target.is_dir():
                raise AppError("bad_parameter", details={"field": "path"})
            target = target.resolve()
            before = stamp(target)
            descriptor, temporary = tempfile.mkstemp(prefix=".ccwa-download-", dir=target.parent)
            sid = str(uuid4())
            self.sinks[sid] = {"target": target, "before": before, "temporary": Path(temporary),
                "file": os.fdopen(descriptor, "wb"), "hash": hashlib.sha256(), "offset": 0}
            return {"sink_id": sid}

    def sink(self, args):
        self.check()
        if type(args) is not dict or not isinstance(args.get("sink_id"), str):
            raise AppError("bad_parameter")
        value = self.sinks.get(args["sink_id"])
        if value is None:
            raise AppError("not_found")
        return value

    def write(self, args):
        with self.lock:
            sink = self.sink(args)
            if sink["file"].closed:
                raise AppError("busy", details={"reason": "save_awaiting_commit"})
            encoded = args.get("bytes_base64")
            if type(args.get("offset")) is not int or args["offset"] != sink["offset"]:
                raise AppError("range_invalid")
            if not isinstance(encoded, str) or len(encoded) > 1398104:
                raise AppError("input_too_large")
            try:
                data = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                raise AppError("bad_parameter") from None
            if not 1 <= len(data) <= 1048576:
                raise AppError("range_invalid")
            sink["file"].write(data)
            sink["hash"].update(data)
            sink["offset"] += len(data)
            return {"offset": sink["offset"]}

    def commit(self, args):
        with self.lock:
            sink = self.sink(args)
            if type(args.get("size")) is not int or args["size"] != sink["offset"] or args.get("sha256") != sink["hash"].hexdigest():
                raise AppError("integrity_failed")
            if stamp(sink["target"]) != sink["before"]:
                raise AppError("revision_conflict")
            if not sink["file"].closed:
                sink["file"].flush()
                os.fsync(sink["file"].fileno())
                sink["file"].close()
            os.replace(sink["temporary"], sink["target"])
            del self.sinks[args["sink_id"]]
            return {"saved": True}

    @staticmethod
    def discard(sink):
        sink["file"].close()
        sink["temporary"].unlink(missing_ok=True)

    def abort(self, args):
        with self.lock:
            self.sink(args)
            self.discard(self.sinks[args["sink_id"]])
            del self.sinks[args["sink_id"]]
            return {"aborted": True}

    def close(self):
        with self.lock:
            for sid, sink in tuple(self.sinks.items()):
                self.discard(sink)
                del self.sinks[sid]
