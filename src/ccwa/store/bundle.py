# feature_ids: REC-04, REC-07, NFR-07
"""Validated .ccwa packages: consistent SQLite backups and inert import preview."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
from uuid import uuid4
import zipfile

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef, ExchangeKey, encode_step_id, parse_uuid, parse_day
from ccwa.store.db import backup, canonical, opened, now_us
from ccwa.store.raw import RawDay


def file_hash(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024*1024), b""):
            result.update(block)
    return result.hexdigest()


def atomic_json(path, value):
    temporary = path.with_name(path.name+"."+str(uuid4())+".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _read_json(path, maximum=1024*1024):
    if path.stat().st_size > maximum:
        raise AppError("input_too_large")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, ValueError):
        raise AppError("integrity_failed", details={"reason": "invalid_bundle_json"}) from None


def safe_child(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    if path.is_absolute() or not path.parts or any(part in (".", "..") or ":" in part or "\\" in part for part in path.parts):
        raise AppError("integrity_failed", details={"reason": "unsafe_bundle_path"})
    target = root.joinpath(*path.parts).resolve()
    if not target.is_relative_to(root.resolve()):
        raise AppError("integrity_failed", details={"reason": "unsafe_bundle_path"})
    return target


class BundleManager:
    def __init__(self, store, artifacts=None, *, max_bytes=20*1024**3, max_members=10000, clock_us=None, fault_hook=None):
        self.store = store
        self.catalog = store.catalog
        self.root = store.root
        self.artifacts = artifacts
        self.max_bytes = max_bytes
        self.max_members = max_members
        self.clock_us = clock_us or now_us
        self.fault_hook = fault_hook

    def export(self, days, target: Path):
        refs = sorted(set(days), key=lambda ref: (str(ref.source_id), ref.day))
        if not refs or len(refs) > self.max_members:
            raise AppError("bad_parameter", details={"field": "days"})
        target = Path(target)
        if target.exists():
            raise AppError("revision_conflict", details={"reason": "export_target_exists"})
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = self.root/"exports"/".staging"/str(uuid4())
        staging.mkdir(parents=True)
        final_temp = target.with_name(target.name+"."+str(uuid4())+".tmp")
        try:
            manifest = {"bundle_id": str(uuid4()), "format_version": 1, "exported_at": self.clock_us(),
                        "producer_version": "0.5.0", "sources": [], "days": [], "incomplete": False, "file_lengths": {}}
            sources = set()
            step_ids = []
            for ref in refs:
                source = str(ref.source_id)
                relative = f"sources/{source}/{ref.day.isoformat()}/raw.sqlite"
                path = safe_child(staging, relative)
                backup(self.catalog.path_for(ref), path)
                raw = RawDay(path, source_id=source, day=ref.day.isoformat(), readonly=True)
                try:
                    verified = raw.verify()
                    count = raw.connection.execute("SELECT COUNT(*) FROM exchanges").fetchone()[0]
                    step_ids.extend(encode_step_id(ExchangeKey(source, row[0])) for row in raw.connection.execute("SELECT exchange_id FROM exchanges"))
                    unfinished = raw.connection.execute("""SELECT COUNT(*) FROM exchanges e WHERE NOT EXISTS
                      (SELECT 1 FROM lifecycle_events l WHERE e.exchange_id=l.exchange_id AND l.kind='exchange_end')""").fetchone()[0]
                    incomplete_facts = raw.connection.execute("SELECT (SELECT COUNT(*) FROM gaps)+(SELECT COUNT(*) FROM legacy_records)").fetchone()[0]
                    manifest["incomplete"] = manifest["incomplete"] or unfinished > 0 or incomplete_facts > 0
                    if source not in sources:
                        meta = dict(raw.connection.execute("SELECT * FROM raw_meta WHERE id=1").fetchone())
                        source_meta = {"source_id": source, "host": meta["source_host"], "producer_version": meta["producer_version"]}
                        atomic_json(staging/"sources"/source/"source.json", source_meta)
                        manifest["sources"].append(source_meta)
                        sources.add(source)
                    manifest["days"].append({"source_id": source, "day": ref.day.isoformat(), "raw_commit_seq": verified["commit_seq"],
                                              "schema_version": 1, "exchange_count": count, "raw_sha256": file_hash(path)})
                finally:
                    raw.close()
            from ccwa.store.artifacts import ArtifactStore
            artifacts = self.artifacts or ArtifactStore(self.root).start(recover=False)
            # Imported labels are durable even before their raw facts have been
            # replayed. Wait for identity publication instead of exporting a
            # successful bundle that silently drops those labels.
            if artifacts.has_thread_annotations(sources) and not self.catalog.thread_lookup_complete(step_ids):
                raise AppError("capability_unavailable", details={"required_capabilities": ["timeline"],
                    "state": "building", "reason": "thread_index_required_for_export"})
            annotations = artifacts.export_annotations(step_ids)
            (staging/"annotations.jsonl").write_text("".join(canonical(value)+"\n" for value in annotations), encoding="utf-8")
            thread_annotations = artifacts.export_thread_annotations(self.catalog.thread_ids_for_steps(step_ids))
            if thread_annotations:
                from ccwa.store.bundle_annotations import validate_threads
                validate_threads(thread_annotations, sources)
                manifest["format_version"] = 2
                (staging/"thread_annotations.jsonl").write_text("".join(canonical(value)+"\n" for value in thread_annotations), encoding="utf-8")
            payloads = sorted(path for path in staging.rglob("*") if path.is_file() and not path.name.endswith(("-wal", "-shm")))
            manifest["file_lengths"] = {path.relative_to(staging).as_posix(): path.stat().st_size for path in payloads}
            atomic_json(staging/"manifest.json", manifest)
            payloads.append(staging/"manifest.json")
            (staging/"checksums.sha256").write_text("".join(f"{file_hash(path)}  {path.relative_to(staging).as_posix()}\n" for path in sorted(payloads)), encoding="utf-8")
            payloads.append(staging/"checksums.sha256")
            with zipfile.ZipFile(final_temp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as bundle:
                for path in sorted(payloads):
                    bundle.write(path, path.relative_to(staging).as_posix())
            with final_temp.open("r+b") as stream:
                os.fsync(stream.fileno())
            # Publishing must not silently overwrite a file created while export ran.
            if target.exists():
                raise AppError("revision_conflict", details={"reason": "export_target_exists"})
            os.rename(final_temp, target)
            return manifest
        finally:
            shutil.rmtree(staging)
            if final_temp.exists():
                final_temp.unlink()

    def preview(self, bundle_path: Path):
        token = str(uuid4())
        staging = self.root/"imports"/".staging"/token
        staging.mkdir(parents=True)
        try:
            with zipfile.ZipFile(bundle_path, "r") as bundle:
                members = bundle.infolist()
                if len(members) > self.max_members or sum(member.file_size for member in members) > self.max_bytes:
                    raise AppError("input_too_large")
                folded = set()
                for member in members:
                    name = member.filename
                    mode = member.external_attr >> 16
                    if (name.casefold() in folded or member.is_dir() or member.compress_type != zipfile.ZIP_STORED
                            or stat.S_IFMT(mode) not in (0, stat.S_IFREG) or member.flag_bits & 1):
                        raise AppError("integrity_failed", details={"reason": "unsafe_zip_member"})
                    folded.add(name.casefold())
                    parts = name.split("/")
                    allowed = name in ("manifest.json", "checksums.sha256", "annotations.jsonl", "thread_annotations.jsonl")
                    if len(parts) in (3, 4) and parts[0] == "sources":
                        parse_uuid(parts[1])
                        allowed = len(parts) == 3 and parts[2] == "source.json"
                        if len(parts) == 4:
                            parse_day(parts[2])
                            allowed = parts[3] == "raw.sqlite"
                    if not allowed:
                        raise AppError("integrity_failed", details={"reason": "unexpected_bundle_member"})
                    target = safe_child(staging, name)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(member) as source, target.open("xb") as destination:
                        copied = 0
                        for block in iter(lambda: source.read(1024*1024), b""):
                            copied += len(block)
                            if copied > member.file_size:
                                raise AppError("integrity_failed", details={"reason": "zip_length"})
                            destination.write(block)
                        if copied != member.file_size:
                            raise AppError("integrity_failed", details={"reason": "zip_length"})
                        destination.flush()
                        os.fsync(destination.fileno())
            manifest = self._validate(staging)
            conflicts = self._conflicts(manifest, staging=staging)
            report = {"preview_token": token, "expires_at": self.clock_us()+600*1_000_000,
                      "catalog_revision": self.catalog.revision, "bundle_sha256": file_hash(bundle_path),
                      "manifest": manifest, "conflicts": conflicts, "can_commit": not conflicts,
                      "bundle_id": manifest["bundle_id"], "sources": manifest["sources"], "days": manifest["days"],
                      "bytes": sum(manifest["file_lengths"].values()), "validation": {"state": "verified", "files": len(manifest["file_lengths"])+2}}
            atomic_json(staging/"preview.json", report)
            return report
        except (zipfile.BadZipFile, OSError, KeyError, TypeError, ValueError) as error:
            shutil.rmtree(staging)
            raise AppError("integrity_failed", details={"reason": "invalid_bundle", "kind": type(error).__name__}) from None
        except BaseException:
            shutil.rmtree(staging)
            raise

    def _validate(self, staging):
        manifest = _read_json(staging/"manifest.json")
        if not isinstance(manifest, dict) or type(manifest.get("format_version")) is not int or manifest["format_version"] not in (1, 2):
            raise AppError("source_unavailable", details={"reason": "unsupported_bundle_version"})
        parse_uuid(manifest["bundle_id"], "bundle_id")
        expected = {"manifest.json", "checksums.sha256", "annotations.jsonl"}
        if manifest["format_version"] == 2:
            expected.add("thread_annotations.jsonl")
        if not manifest["days"] or not isinstance(manifest["file_lengths"], dict):
            raise AppError("integrity_failed", details={"reason": "invalid_manifest"})
        day_keys = set()
        source_keys = set()
        step_ids = set()
        for source in manifest["sources"]:
            sid = str(parse_uuid(source["source_id"]))
            if sid in source_keys:
                raise AppError("integrity_failed", details={"reason": "duplicate_source"})
            source_keys.add(sid)
            expected.add(f"sources/{sid}/source.json")
            if _read_json(staging/f"sources/{sid}/source.json", 65536) != source:
                raise AppError("integrity_failed", details={"reason": "source_metadata"})
        for item in manifest["days"]:
            ref = DayRef(item["source_id"], item["day"])
            key = (str(ref.source_id), ref.day.isoformat())
            if key in day_keys or key[0] not in source_keys:
                raise AppError("integrity_failed", details={"reason": "duplicate_or_missing_source_day"})
            day_keys.add(key)
            relative = f"sources/{key[0]}/{key[1]}/raw.sqlite"
            expected.add(relative)
            path = staging/relative
            if item["schema_version"] != 1 or file_hash(path) != item["raw_sha256"]:
                raise AppError("integrity_failed", details={"reason": "raw_hash_or_version"})
            raw = RawDay(path, source_id=key[0], day=key[1], readonly=True)
            try:
                result = raw.verify()
                count = raw.connection.execute("SELECT COUNT(*) FROM exchanges").fetchone()[0]
                step_ids.update(encode_step_id(ExchangeKey(key[0], row[0])) for row in raw.connection.execute("SELECT exchange_id FROM exchanges"))
                if result["commit_seq"] != item["raw_commit_seq"] or count != item["exchange_count"]:
                    raise AppError("integrity_failed", details={"reason": "raw_manifest_mismatch"})
            finally:
                raw.close()
        actual = {path.relative_to(staging).as_posix() for path in staging.rglob("*") if path.is_file()
                  and path.name not in ("preview.json",) and not path.name.endswith(("-wal", "-shm"))}
        if actual != expected or set(manifest["file_lengths"]) != expected-{"manifest.json", "checksums.sha256"}:
            raise AppError("integrity_failed", details={"reason": "unexpected_bundle_members"})
        checksums = {}
        if (staging/"checksums.sha256").stat().st_size > 2*1024*1024:
            raise AppError("input_too_large")
        for line in (staging/"checksums.sha256").read_text(encoding="utf-8").splitlines():
            sha, name = line.split("  ", 1)
            if name in checksums or len(sha) != 64:
                raise AppError("integrity_failed", details={"reason": "checksum_manifest"})
            checksums[name] = sha
        if set(checksums) != expected-{"checksums.sha256"}:
            raise AppError("integrity_failed", details={"reason": "checksum_members"})
        for name, sha in checksums.items():
            path = safe_child(staging, name)
            if file_hash(path) != sha or (name in manifest["file_lengths"] and path.stat().st_size != manifest["file_lengths"][name]):
                raise AppError("integrity_failed", details={"reason": "checksum_or_length"})
        seen_annotations = set()
        from ccwa.store.annotations import validate_annotation
        for annotation in self.read_annotations(staging):
            validate_annotation(annotation)
            step = annotation["target_step_id"]
            if step not in step_ids or step in seen_annotations:
                raise AppError("integrity_failed", details={"reason": "annotation_target"})
            seen_annotations.add(step)
        from ccwa.store.bundle_annotations import validate_threads
        validate_threads(self.read_thread_annotations(staging), source_keys)
        return manifest

    @staticmethod
    def read_thread_annotations(staging):
        from ccwa.store.bundle_annotations import read_threads
        return read_threads(staging)

    @staticmethod
    def read_annotations(staging):
        values = []
        with (staging/"annotations.jsonl").open("r", encoding="utf-8") as stream:
            while line := stream.readline(300000):
                if len(line) >= 300000 or not line.endswith("\n"):
                    raise AppError("integrity_failed", details={"reason": "annotation_length"})
                values.append(json.loads(line))
        return values

    def _conflicts(self, manifest, *, staging=None):
        conflicts = []
        with opened(self.catalog.path, readonly=True) as connection:
            if connection.execute("SELECT 1 FROM imported_bundles WHERE bundle_id=?", (manifest["bundle_id"],)).fetchone():
                conflicts.append({"code": "already_imported", "bundle_id": manifest["bundle_id"]})
            for item in manifest["days"]:
                row = connection.execute("SELECT * FROM days WHERE source_id=? AND day=?", (item["source_id"], item["day"])).fetchone()
                if row:
                    same = row["raw_sha256"] == item["raw_sha256"]
                    conflicts.append({"code": "already_imported" if same else "source_day_conflict", "source_id": item["source_id"], "day": item["day"]})
        if staging is not None:
            from ccwa.store.artifacts import ArtifactStore
            from ccwa.store.bundle_annotations import conflicts as annotation_conflicts
            artifacts = self.artifacts or ArtifactStore(self.root).start(recover=False)
            conflicts.extend(annotation_conflicts(artifacts, self.read_annotations(staging), self.read_thread_annotations(staging)))
        return conflicts

    def confirm(self, preview_token, *, reservation=None, job_id=None):
        from ccwa.store.maintenance import Maintenance
        return Maintenance(self).confirm(preview_token, reservation=reservation, job_id=job_id)

    def recover(self):
        from ccwa.store.maintenance import Maintenance
        return Maintenance(self).recover()

    def preview_delete(self, days):
        from ccwa.store.retention import Retention
        return Retention(self).preview_delete(days)

    def confirm_delete(self, token, *, reservation=None, job_id=None, automatic=False):
        from ccwa.store.retention import Retention
        return Retention(self).confirm_delete(token, reservation=reservation, job_id=job_id, automatic=automatic)
