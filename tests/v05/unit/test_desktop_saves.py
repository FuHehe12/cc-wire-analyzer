"""Native transfers never replace the user's destination before verification."""
import base64
import hashlib
from types import SimpleNamespace

import pytest

from ccwa.app.desktop import DesktopBridge
from ccwa.app.desktop_saves import NativeSaves
from ccwa.core.errors import AppError


def save_bridge(selection):
    bridge = DesktopBridge(SimpleNamespace(trusted=lambda url: True))
    bridge._window = SimpleNamespace(get_current_url=lambda: "local",
        create_file_dialog=lambda *args, **kwargs: selection)
    return bridge


@pytest.mark.parametrize("shape", [str, list, tuple])
def test_native_save_preserves_complete_dialog_path_and_file_bytes(tmp_path, shape):
    target = tmp_path / "本地 保存.ccwa"
    bridge = save_bridge(str(target) if shape is str else shape([str(target)]))
    assert bridge._choose_save(target.name) == str(target)
    sink = bridge.save_begin({"filename": target.name})
    data = bytes(range(256))*695 + b"!"
    assert bridge.save_write(sink | {"offset": 0, "bytes_base64": base64.b64encode(data).decode()}) == {
        "offset": len(data)}
    assert not target.exists()
    assert bridge.save_commit(sink | {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}) == {"saved": True}
    assert target.read_bytes() == data
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("cancelled", [None, "", (), []])
def test_cancelled_native_save_has_no_sink(cancelled):
    bridge = save_bridge(cancelled)
    assert bridge.save_begin({"filename": "sample"}) is None
    assert not bridge._saves.sinks


@pytest.mark.parametrize("sequence", [False, True])
def test_directory_dialog_enrolls_the_whole_selection(tmp_path, sequence):
    from ccwa.app.directories import Directories
    from ccwa.app.files import current_user_sid

    target = tmp_path/"picked"
    target.mkdir()
    bridge = save_bridge([str(target)] if sequence else str(target))
    checked = []
    bridge._session.bootstrap = checked.append
    bridge._session.config = SimpleNamespace(home=tmp_path, test_root=tmp_path)
    result = bridge.choose_directory()
    assert checked == ["local", "local"]
    assert result["label"] == "picked"
    assert Directories(tmp_path, current_user_sid(), test_root=tmp_path).resolve(result["cwd_token"]) == target


def test_invalid_dialog_target_never_opens_a_temporary_file(tmp_path, monkeypatch):
    def unexpected(**kwargs):
        pytest.fail("invalid destination reached file creation")
    monkeypatch.setattr("ccwa.app.desktop_saves.tempfile.mkstemp", unexpected)
    for target in ("C", ".", str(tmp_path.anchor), str(tmp_path), str(tmp_path/"missing"/"out"),
                   [str(tmp_path/"one"), str(tmp_path/"two")], [None]):
        with pytest.raises(AppError) as error:
            save_bridge(target).save_begin({"filename": "out"})
        assert error.value.code == "bad_parameter"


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
