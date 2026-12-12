"""Fixed-source download, persisted verification, replacement and rollback."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

import pytest

from ccwa.app import updates
from ccwa.app.update_source import ReleaseSource, LATEST_API, REPOSITORY, allowed
from ccwa.app.update_install import install_plan
from ccwa.core.errors import AppError
from ccwa.query.jobs import JobManager
from ccwa.store.artifacts import ArtifactStore


class Response(io.BytesIO):
    def __init__(self, value, url):
        super().__init__(value)
        self.url = url

    def geturl(self):
        return self.url


class Source:
    def __init__(self):
        self.data = b"synthetic executable\0"*7000
        self.sha = hashlib.sha256(self.data).hexdigest()
        self.base = f"https://github.com/{REPOSITORY}/releases/download/v9.0.1/"
        self.name = "cc-wire-analyzer-v9.0.1-windows.exe"
        self.sums = (self.sha+"  "+self.name+"\n").encode()
        self.calls = []
        self.metadata = {"tag_name": "v9.0.1", "body": "Synthetic release", "assets": [
            {"name": self.name, "browser_download_url": self.base+self.name, "size": len(self.data)},
            {"name": "SHA256SUMS.txt", "browser_download_url": self.base+"SHA256SUMS.txt", "size": len(self.sums)}]}

    def open(self, request, timeout):
        self.calls.append(request.full_url)
        value = json.dumps(self.metadata).encode() if request.full_url == LATEST_API else self.sums if request.full_url.endswith(".txt") else self.data
        return Response(value, request.full_url)


@pytest.mark.parametrize("url", ["http://github.com/a", "https://github.com.attacker.invalid/x",
    "https://github.com@attacker.invalid/", "https://127.0.0.1/a", "https://github.com:444/a",
    "https://user@github.com/a", "https://github.com/a#fragment"])
def test_source_rejects_before_network(url):
    with pytest.raises(AppError) as caught:
        allowed(url)
    assert caught.value.code == "integrity_failed"


@pytest.mark.parametrize("damage", ["missing", "wrong", "duplicate", "truncated", "redirect"])
def test_failed_verification_never_yields_installable_download(tmp_path, damage):
    source = Source()
    service = ReleaseSource(opener=source)
    release = service.latest("win32")
    if damage == "missing":
        source.sums = b""
    elif damage == "wrong":
        source.sums = source.sums.replace(source.sha.encode(), b"0"*64)
    elif damage == "duplicate":
        source.sums *= 2
    elif damage == "truncated":
        source.data = source.data[:-1]
    else:
        source.open = lambda *args, **kwargs: Response(b"", "https://attacker.invalid/a")
    with pytest.raises(AppError) as caught:
        service.download(release, tmp_path/"download.part", lambda *args: None)
    assert caught.value.code == "integrity_failed"


def test_rejects_missing_checksums_at_metadata_stage():
    source = Source()
    source.metadata["assets"].pop()
    with pytest.raises(AppError) as caught:
        ReleaseSource(opener=source).latest("win32")
    assert caught.value.details["reason"] == "update_asset_or_checksums_missing"


@pytest.mark.parametrize("damage,reason", [("missing", "update_asset_or_checksums_missing"),
    ("wrong", "update_checksum_mismatch"), ("offline", "update_source_unavailable")])
def test_update_status_retains_the_specific_safe_failure(tmp_path, monkeypatch, damage, reason):
    import urllib.error
    monkeypatch.setattr(updates, "write_json", lambda path, value, sid: path.write_text(json.dumps(value)))
    repository = ArtifactStore(tmp_path / "artifacts").start()
    manager = JobManager(repository)
    source = Source()
    service = updates.Updates(tmp_path, None, "9.0.0", manager, source=ReleaseSource(opener=source), platform="win32").start()
    manager.start()
    def submit(operation):
        reservation = repository.idem_begin("ui", operation, str(uuid4()), {})
        result = service.submit(operation, {"_context": {"reservation": reservation, "owner": "ui"}})
        assert manager.wait_idle()
        return manager.get(result["job_id"])
    try:
        if damage == "wrong":
            assert submit("ui.update.check")["state"] == "succeeded"
            source.sums = source.sums.replace(source.sha.encode(), b"0" * 64)
            result = submit("ui.update.download")
        else:
            if damage == "missing":
                source.metadata["assets"].pop()
            else:
                def offline(*args, **kwargs):
                    raise urllib.error.URLError("synthetic private diagnostic must not be copied")
                source.open = offline
            result = submit("ui.update.check")
        assert result["state"] == "failed"
        state = service.status()
        assert not state["can_apply"] and not state["sha256_verified"]
        assert state["last_error_reason"] == reason
        assert "synthetic private diagnostic" not in json.dumps(state)
    finally:
        manager.close(); repository.close()


def test_real_jobs_download_persist_rehash_and_native_target_cas(tmp_path, monkeypatch):
    # File permission enforcement is covered by service HTTP tests; no system paths here.
    monkeypatch.setattr(updates, "write_json", lambda path, value, sid: path.write_text(json.dumps(value), encoding="utf-8"))
    monkeypatch.setattr("ccwa.app.update_journal.write_json", updates.write_json)
    repository = ArtifactStore(tmp_path/"artifacts").start()
    manager = JobManager(repository)
    source = Source()
    service = updates.Updates(tmp_path, None, "9.0.0", manager,
        source=ReleaseSource(opener=source), platform="win32", frozen=True).start()
    assert source.calls == [] and not service.status()["sha256_verified"]
    manager.start()
    def job(operation):
        reservation = repository.idem_begin("ui", operation, str(uuid4()), {})
        accepted = service.submit(operation, {"_context": {"reservation": reservation, "owner": "ui"}})
        assert manager.wait_idle()
        result = manager.get(accepted["job_id"])
        assert result["state"] == "succeeded", result
    try:
        job("ui.update.check")
        job("ui.update.download")
        state = service.status()
        assert state["sha256_verified"] and state["can_apply"]
        assert state["downloaded_bytes"] == len(source.data)
        native = tmp_path/"app.exe"
        native.write_bytes(b"old executable")
        monkeypatch.setattr(sys, "executable", str(native))
        plan = service.prepare_install(state["download_id"], "boot1")
        native.write_bytes(b"modified after confirmation")
        with pytest.raises(AppError) as caught:
            install_plan(tmp_path, plan["ticket"], "boot1", executable=native, platform="win32", frozen=True)
        assert caught.value.code == "integrity_failed"
        native.write_bytes(b"old executable")
        replacement, _ = install_plan(tmp_path, plan["ticket"], "boot1", executable=native, platform="win32", frozen=True)
        assert native.read_bytes() == source.data
        replacement.rollback()
        assert native.read_bytes() == b"old executable"
        manager.close()
        restored = updates.Updates(tmp_path, None, "9.0.0", JobManager(repository), platform="win32", frozen=True).start()
        assert restored.status()["sha256_verified"]
        (restored.root/(state["download_id"]+".verified")).write_bytes(b"tampered")
        with pytest.raises(AppError) as caught:
            restored.prepare_install(state["download_id"], "boot2")
        assert caught.value.code == "integrity_failed"
        assert not restored.status()["can_apply"]
    finally:
        manager.close()


def test_restart_with_invalid_manifest_does_not_break_application(tmp_path):
    directory = tmp_path/"updates"
    directory.mkdir()
    (directory/"verified.json").write_text("broken json")
    manager = JobManager(ArtifactStore(tmp_path/"artifacts").start())
    service = updates.Updates(tmp_path, None, "9.0.0", manager, frozen=False).start()
    assert service.status()["last_error"] == "integrity_failed"
    assert service.status()["apply_reason"] == "source_run"


def test_successful_new_version_start_does_not_mislabel_its_download_as_corrupt(tmp_path):
    root = tmp_path/"updates"
    root.mkdir()
    source = Source()
    identity = str(uuid4())
    (root/(identity+".verified")).write_bytes(source.data)
    (root/"verified.json").write_text(json.dumps({"download_id": identity, "version": "9.0.1", "platform": "win32",
        "sha256": source.sha, "asset": {"name": source.name, "size": len(source.data)}}))
    service = updates.Updates(tmp_path, None, "9.0.1", JobManager(ArtifactStore(tmp_path/"artifacts").start()),
        platform="win32", frozen=True).start()
    assert service.status()["last_error"] is None
    assert service.status()["can_apply"] is False


@pytest.mark.parametrize("cause", ["cancel", "disk"])
def test_cancel_or_disk_failure_never_publishes_late_verified_result(tmp_path, monkeypatch, cause):
    import threading
    from ccwa.query.jobs import JobCancelled
    repository = ArtifactStore(tmp_path/"artifacts").start()
    manager = JobManager(repository)
    entered, release = threading.Event(), threading.Event()
    class Delayed:
        def download(self, metadata, target, progress):
            target.write_bytes(b"partial")
            entered.set()
            assert release.wait(5)
            if cause == "disk":
                raise OSError("synthetic disk full")
            # Even a non-cooperating transport cannot publish after cancellation.
            return "0"*64
    service = updates.Updates(tmp_path, None, "9.0.0", manager, source=Delayed()).start()
    service.release = {"version": "9.0.1", "notes": "", "asset": {"name": "synthetic", "size": 7}}
    manager.start()
    try:
        reservation = repository.idem_begin("ui", "ui.update.download", str(uuid4()), {})
        job = service.submit("ui.update.download", {"_context": {"reservation": reservation, "owner": "ui"}})
        assert entered.wait(5)
        if cause == "cancel":
            current = manager.get(job["job_id"])
            manager.cancel(job["job_id"], expected_revision=current["revision"])
        release.set()
        assert manager.wait_idle()
        assert manager.get(job["job_id"])["state"] == ("cancelled" if cause == "cancel" else "failed")
        assert not list(service.root.glob("*.part")) and not list(service.root.glob("*.verified"))
        assert not service.status()["sha256_verified"]
    finally:
        release.set()
        manager.close()
