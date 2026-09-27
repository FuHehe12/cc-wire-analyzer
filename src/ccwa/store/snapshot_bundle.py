# feature_ids: TOOL-02, REC-07, NFR-07
"""Checksummed .ccwasnap interchange; preview never publishes snapshots."""
from __future__ import annotations

import hashlib
import codecs
import json
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4
import zipfile

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import parse_uuid, decode_step_id
from ccwa.store.bundle import file_hash, safe_child, atomic_json
from ccwa.store.db import opened, transaction, canonical
from ccwa.store.prompt_snapshots import metadata_fields


class SnapshotBundles:
    def __init__(self, snapshots, *, max_bytes=20*1024**3, max_members=10000):
        self.snapshots = snapshots
        self.root = snapshots.artifacts.root/"snapshot-imports"
        self.max_bytes, self.max_members = max_bytes, max_members

    def export(self, ids, target, *, checkpoint=None):
        ids = sorted({str(parse_uuid(sid, "prompt_snapshot_id")) for sid in ids})
        if not ids or len(ids) > 1000:
            raise bad_parameter("ids", "expected_1_to_1000")
        values = [self.snapshots.get(sid) for sid in ids]
        metadata = canonical(values).encode("utf-8")
        if len(metadata) > 8*1024*1024:
            raise AppError("input_too_large")
        target = Path(target)
        temporary = target.with_name(target.name+"."+str(uuid4())+".tmp")
        lengths, sums, content = {}, {}, {}
        for value in values:
            for section in value["sections"]:
                content.setdefault(section["content_hash"], (value["prompt_snapshot_id"], section))
        if len(content)+3 > self.max_members or sum(section["utf8_bytes"] for _, section in content.values())+len(metadata) > self.max_bytes:
            raise AppError("input_too_large")
        try:
            with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_STORED, allowZip64=True) as bundle:
                bundle.writestr("snapshots.json", metadata)
                lengths["snapshots.json"] = len(metadata)
                sums["snapshots.json"] = hashlib.sha256(metadata).hexdigest()
                completed = 0
                for sha, (sid, section) in sorted(content.items()):
                    relative = f"contents/{sha}.utf8"
                    with bundle.open(relative, "w", force_zip64=True) as stream:
                        for block in self.snapshots.iter_content(sid, section["section_id"]):
                            stream.write(block)
                            completed += len(block)
                            if checkpoint:
                                checkpoint(completed)
                    lengths[relative] = section["utf8_bytes"]
                    sums[relative] = sha
                manifest = {"format": "ccwasnap", "format_version": 1, "bundle_id": str(uuid4()),
                    "exported_at": self.snapshots.clock_us(), "file_lengths": lengths, "sha256": sums}
                bundle.writestr("manifest.json", canonical(manifest).encode("utf-8"))
            with temporary.open("r+b") as stream:
                os.fsync(stream.fileno())
            # Atomic and exclusive on Windows and POSIX; a racing file cannot
            # be replaced. Both paths are on the same controlled filesystem.
            os.link(temporary, target)
            return manifest
        except FileExistsError:
            raise AppError("revision_conflict") from None
        finally:
            temporary.unlink(missing_ok=True)

    def preview(self, bundle_path, *, checkpoint=None):
        token = str(uuid4())
        staging = self.root/token
        staging.mkdir(parents=True)
        try:
            with zipfile.ZipFile(bundle_path, "r") as bundle:
                infos = bundle.infolist()
                if len(infos) > self.max_members or sum(i.file_size for i in infos) > self.max_bytes:
                    raise AppError("input_too_large")
                seen, completed = set(), 0
                for info in infos:
                    name, mode = info.filename, info.external_attr >> 16
                    if (name.casefold() in seen or info.is_dir() or info.compress_type != zipfile.ZIP_STORED or
                            info.flag_bits & 1 or stat.S_IFMT(mode) not in (0, stat.S_IFREG) or
                            (name not in ("manifest.json", "snapshots.json") and not re.fullmatch(r"contents/[0-9a-f]{64}\.utf8", name))):
                        raise AppError("integrity_failed", details={"reason": "unsafe_snapshot_member"})
                    seen.add(name.casefold())
                    path = safe_child(staging, name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(info) as source, path.open("xb") as target:
                        copied = 0
                        for block in iter(lambda: source.read(1024*1024), b""):
                            copied += len(block)
                            completed += len(block)
                            if copied > info.file_size:
                                raise AppError("integrity_failed")
                            target.write(block)
                            if checkpoint:
                                checkpoint(completed)
                        if copied != info.file_size:
                            raise AppError("integrity_failed")
            manifest, values = self._validate(staging)
            conflicts = []
            for value in values:
                try:
                    existing = self.snapshots.get(value["prompt_snapshot_id"])
                except AppError as error:
                    if error.code != "not_found":
                        raise
                    continue
                conflicts.append({"prompt_snapshot_id": value["prompt_snapshot_id"],
                                  "code": "already_imported" if existing == value else "revision_conflict"})
            report = {"preview_token": token, "bundle_id": manifest["bundle_id"], "count": len(values),
                "object_ids": [v["prompt_snapshot_id"] for v in values], "bytes": sum(manifest["file_lengths"].values()),
                "conflicts": conflicts, "can_commit": not any(c["code"] != "already_imported" for c in conflicts),
                "validation": {"state": "verified", "files": len(manifest["file_lengths"])+1},
                "expires_at": self.snapshots.clock_us()+600_000_000, "bundle_sha256": file_hash(bundle_path)}
            # Stage digest is checked again at confirmation, independent of the
            # upload lifetime and without trusting uploaded display names.
            report["manifest_sha256"] = file_hash(staging/"manifest.json")
            with opened(self.snapshots.path) as connection, transaction(connection):
                connection.execute("INSERT INTO snapshot_previews VALUES(?,'import',?,?,0)", (token, canonical(report), report["expires_at"]))
            return report
        except (zipfile.BadZipFile, OSError, ValueError, TypeError, KeyError):
            shutil.rmtree(staging)
            raise AppError("integrity_failed", details={"reason": "invalid_snapshot_bundle"}) from None
        except BaseException:
            shutil.rmtree(staging)
            raise

    def _validate(self, staging):
        def read(name, maximum):
            path = staging/name
            if path.stat().st_size > maximum:
                raise AppError("input_too_large")
            return json.loads(path.read_text(encoding="utf-8"))
        manifest = read("manifest.json", 2*1024*1024)
        if manifest.get("format") != "ccwasnap" or manifest.get("format_version") != 1:
            raise AppError("source_unavailable", details={"reason": "unsupported_snapshot_bundle"})
        parse_uuid(manifest["bundle_id"], "bundle_id")
        values = read("snapshots.json", 8*1024*1024)
        if not isinstance(values, list) or not values or len(values) > 1000:
            raise AppError("integrity_failed")
        expected, ids = {"snapshots.json"}, set()
        for value in values:
            if set(value) != {"prompt_snapshot_id", "name", "note", "tags", "revision", "created_at", "source_step_id", "source_ref",
                              "sections", "content_hashes", "normalization_version", "provenance"}:
                raise AppError("integrity_failed", details={"reason": "snapshot_metadata_fields"})
            sid = str(parse_uuid(value["prompt_snapshot_id"], "prompt_snapshot_id"))
            if sid in ids or sid != value["prompt_snapshot_id"]:
                raise AppError("integrity_failed")
            ids.add(sid)
            metadata_fields(value["name"], value["note"], value["tags"])
            if value["source_step_id"] is not None:
                decode_step_id(value["source_step_id"])
            if type(value["revision"]) is not int or value["revision"] < 1 or type(value["created_at"]) is not int or value["created_at"] < 0:
                raise AppError("integrity_failed")
            if not isinstance(value["sections"], list) or not 1 <= len(value["sections"]) <= 1000:
                raise AppError("integrity_failed")
            if value["content_hashes"] != [s["content_hash"] for s in value["sections"]]:
                raise AppError("integrity_failed")
            for ordinal, section in enumerate(value["sections"]):
                if section["section_id"] != str(ordinal) or not re.fullmatch("[0-9a-f]{64}", section["content_hash"]):
                    raise AppError("integrity_failed")
                path = f"contents/{section['content_hash']}.utf8"
                expected.add(path)
                decoder = codecs.getincrementaldecoder("utf-8")()
                chars = 0
                with safe_child(staging, path).open("rb") as stream:
                    for block in iter(lambda: stream.read(1024*1024), b""):
                        chars += len(decoder.decode(block))
                chars += len(decoder.decode(b"", final=True))
                if chars != section["unicode_chars"] or safe_child(staging, path).stat().st_size != section["utf8_bytes"]:
                    raise AppError("integrity_failed")
        actual = {p.relative_to(staging).as_posix() for p in staging.rglob("*") if p.is_file()}
        if actual != expected|{"manifest.json"} or set(manifest["file_lengths"]) != expected or set(manifest["sha256"]) != expected:
            raise AppError("integrity_failed")
        for name in expected:
            path = safe_child(staging, name)
            sha = file_hash(path)
            if path.stat().st_size != manifest["file_lengths"][name] or sha != manifest["sha256"][name] or (name.startswith("contents/") and sha != path.stem):
                raise AppError("integrity_failed")
        return manifest, values

    def confirm(self, token, *, job_id=None):
        token = str(parse_uuid(token, "preview_token"))
        staging = self.root/token
        with opened(self.snapshots.path) as connection, transaction(connection):
            report = self.snapshots.consume_preview(connection, token, "import")
            if not report["can_commit"]:
                raise AppError("revision_conflict")
            if file_hash(staging/"manifest.json") != report["manifest_sha256"]:
                raise AppError("integrity_failed")
            _, values = self._validate(staging)
            count = 0
            def content(section):
                with safe_child(staging, f"contents/{section['content_hash']}.utf8").open("rb") as source:
                    yield from iter(lambda: source.read(65536), b"")
            for value in values:
                fields = {k: value[k] for k in ("name", "note", "tags", "source_step_id", "source_ref", "normalization_version", "provenance")}
                count += self.snapshots._insert(connection, value["prompt_snapshot_id"], fields, value["sections"], content, value["created_at"], value["revision"])
            result = {"kind": "mutation", "imported": count, "already_imported": len(values)-count, "object_ids": report["object_ids"]}
            self.snapshots.finish_mutation(connection, result, job_id=job_id)
        shutil.rmtree(staging)
        return result
