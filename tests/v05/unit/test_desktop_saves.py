"""Native transfers never replace the user's destination before verification."""
import base64
import hashlib

import pytest

from ccwa.app.desktop_saves import NativeSaves
from ccwa.core.errors import AppError


def test_native_stream_hash_abort_and_changed_destination(tmp_path):
    target = tmp_path/"用户.ccwa"
    target.write_bytes(b"before")
    saves = NativeSaves(lambda: True, lambda name: target)
    ref = saves.begin({"filename": "用户.ccwa"})
    data = "🙂正文".encode("utf-8")
    assert saves.write(ref | {"offset": 0, "bytes_base64": base64.b64encode(data).decode()}) == {"offset": len(data)}
    assert target.read_bytes() == b"before"
    with pytest.raises(AppError) as error:
        saves.commit(ref | {"size": len(data), "sha256": "0"*64})
    assert error.value.code == "integrity_failed"
    target.write_bytes(b"external edit")
    with pytest.raises(AppError) as error:
        saves.commit(ref | {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    assert error.value.code == "revision_conflict"
    saves.abort(ref)
    assert target.read_bytes() == b"external edit"
    assert list(tmp_path.iterdir()) == [target]
    ref = saves.begin({"filename": "用户.ccwa"})
    saves.write(ref | {"offset": 0, "bytes_base64": base64.b64encode(data).decode()})
    assert saves.commit(ref | {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}) == {"saved": True}
    assert target.read_bytes() == data


def test_native_sink_bounds_origin_and_cancel(tmp_path):
    trusted = [True]
    saves = NativeSaves(lambda: trusted[0], lambda name: tmp_path/name)
    for name in ("../a", "a/b", "a\\b", "a:b", ".."):
        with pytest.raises(AppError):
            saves.begin({"filename": name})
    ref = saves.begin({"filename": "safe.txt"})
    for body in ({"offset": 1, "bytes_base64": "YQ=="}, {"offset": 0, "bytes_base64": "!"},
                 {"offset": 0, "bytes_base64": "A"*1398105}):
        with pytest.raises(AppError):
            saves.write(ref | body)
    trusted[0] = False
    with pytest.raises(AppError) as error:
        saves.write(ref | {"offset": 0, "bytes_base64": "YQ=="})
    assert error.value.code == "origin_denied"
    saves.close()
    assert not list(tmp_path.iterdir())
    assert NativeSaves(lambda: True, lambda name: None).begin({"filename": "a"}) is None


def test_native_commit_can_retry_after_replace_error(tmp_path, monkeypatch):
    import os
    target = tmp_path / "saved.txt"
    target.write_bytes(b"original")
    saves = NativeSaves(lambda: True, lambda name: target)
    ref = saves.begin({"filename": "saved.txt"})
    saves.write(ref | {"offset": 0, "bytes_base64": "YQ=="})
    args = ref | {"size": 1, "sha256": hashlib.sha256(b"a").hexdigest()}
    replace = os.replace
    def blocked(*args):
        raise PermissionError("synthetic destination held open")
    monkeypatch.setattr(os, "replace", blocked)
    with pytest.raises(PermissionError):
        saves.commit(args)
    assert target.read_bytes() == b"original"
    with pytest.raises(AppError) as error:
        saves.write(ref | {"offset": 1, "bytes_base64": "Yg=="})
    assert error.value.code == "busy"
    monkeypatch.setattr(os, "replace", replace)
    assert saves.commit(args) == {"saved": True}
    assert target.read_bytes() == b"a"
