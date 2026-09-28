"""Real format conversion; every original field survives, no arrival facts invented."""
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import zipfile

import pytest
import zstandard as zstd

from ccwa.core.errors import AppError
from ccwa.store import CaptureStore
from ccwa.store.bundle import BundleManager
from ccwa.store.db import canonical
from ccwa.store.legacy import convert
from ccwa.store.legacy_input import fingerprint
from ccwa.store.read_session import FactReadSession


def rows():
    return [{"id": f"old_{n}", "ts_start": f"2026-09-25T10:0{n}:00.000", "ts_end": "2026-09-25T10:09:00.000",
        "method": "POST", "path": "/v1/messages", "upstream": "https://synthetic.invalid/v1/messages",
        "request": {"headers_safe": {"Authorization": "old-redacted"}, "body": {"model": "synthetic",
            "system": [{"type": "text", "text": "系统😀"}], "messages": [{"role": "user", "content": "synthetic 中文"}]}},
        "response": {"status": 200, "total_ms": 400, "content_blocks": [{"type": "text", "text": "response😀"}],
            "usage": {"input_tokens": 4, "output_tokens": 3}}, "extension": {"unknown": [1, None, True, {"future": "kept"}]}}
        for n in range(2)]


def formats(tmp_path):
    original = tmp_path/"2026-09-25.jsonl"
    original.write_text("".join(json.dumps(row, ensure_ascii=False)+"\n" for row in rows()), encoding="utf-8")
    pack = tmp_path/"2026-09-25.pack"
    pack.mkdir()
    skeleton, pool, blobs, lines, blob_raw = bytearray(), bytearray(), [], [], bytearray()
    for row in copy.deepcopy(rows()):
        for field in ("system", "messages"):
            refs = []
            for item in row["request"]["body"][field]:
                raw = canonical(item).encode("utf-8")
                encoded = zstd.ZstdCompressor().compress(raw)
                refs.append(len(blobs))
                blobs.append([len(pool), len(encoded), len(raw)])
                pool.extend(encoded)
                blob_raw.extend(raw)
            row["request"]["body"][field] = {"$cas": refs}
        line = (canonical(row)+"\n").encode("utf-8")
        lines.append([len(skeleton), len(line)])
        skeleton.extend(line)
    mapping = {"pack_schema": 1, "date": "2026-09-25", "count": 2, "blobs": blobs, "lines": lines}
    (pack/"map.json").write_text(canonical(mapping), encoding="utf-8")
    (pack/"skel.jsonl").write_bytes(skeleton)
    (pack/"blobs.zst").write_bytes(pool)
    archive = tmp_path/"old.ccwa"
    with zipfile.ZipFile(archive, "w") as out:
        for path in pack.iterdir():
            out.write(path, path.name)
    cold_mapping = mapping | {"blobs": [item[2] for item in blobs]}
    parts = {"map.json": canonical(cold_mapping).encode(), "skel.jsonl": bytes(skeleton), "blobs.raw": bytes(blob_raw), "idx.jsonl.zst": b""}
    payload = b"".join(parts.values())
    manifest = {"cold_schema": 1, "parts": [[name, len(data)] for name, data in parts.items()],
        "payload_bytes": len(payload), "payload_blake2b": hashlib.blake2b(payload, digest_size=16).hexdigest()}
    cold = tmp_path/"old.ccwz"
    cold.write_bytes((canonical(manifest)+"\n").encode()+zstd.ZstdCompressor().compress(payload))
    return original, pack, archive, cold


@pytest.mark.parametrize("kind", range(4))
def test_full_legacy_field_and_body_roundtrip(tmp_path, kind):
    source = formats(tmp_path)[kind]
    before = fingerprint(source)
    output = tmp_path/"converted.ccwa"
    report = convert([source], output, timezone="Asia/Shanghai")
    assert report["records"] == 2 and report["logical_fields_verified"] and report["input_files_unchanged"]
    assert fingerprint(source) == before
    target = CaptureStore(tmp_path/"target").start()
    try:
        bundles = BundleManager(target)
        preview = bundles.preview(output)
        assert preview["manifest"]["incomplete"]
        bundles.confirm(preview["preview_token"])
        locations = target.catalog.list_locations()
        assert len(locations) == 2
        with FactReadSession(target) as facts:
            from ccwa.core.ids import ExchangeKey, encode_step_id
            for item in locations:
                step = encode_step_id(ExchangeKey(item["source_id"], item["exchange_id"]))
                record = facts.get_exchange(step, include_arrivals=True)
                assert record["capture_state"] == "partial" and record["body"]["request"]["fidelity"] == "reconstructed"
                assert record["arrivals"] == [] and record["started_mono_ns"] is None
                assert all(event["mono_ns"] is None for event in record["events"])
                restored = b"".join(chunk["bytes"] for chunk in facts.iter_wire(step, "request"))
                assert json.loads(restored) == rows()[0]["request"]["body"]
        raw_path = next((tmp_path/"target"/"imports").glob("*/*/raw.sqlite"))
        with sqlite3.connect(raw_path) as db:
            saved = db.execute("SELECT canonical_record_bytes,canonical_sha256 FROM legacy_records ORDER BY input_record_no").fetchall()
            for expected, (data, digest) in zip(rows(), saved):
                assert data == canonical(expected).encode() and hashlib.sha256(data).digest() == digest
            assert db.execute("SELECT source_kind FROM raw_meta").fetchone()[0] == "legacy"
        from ccwa.store.artifacts import ArtifactStore
        from ccwa.store.derived import DerivedStore
        from ccwa.query.workers import ReplayWorkers
        artifacts = ArtifactStore(tmp_path/"target").start()
        try:
            derived = DerivedStore(target.catalog, artifacts).start()
            workers = ReplayWorkers(target, derived, lambda: None)
            staged = [workers.replay_day(item) for item in target.get_watermarks()]
            assert all(staged)
            assert workers.timeline.refresh(staged)["steps"] == 2
        finally:
            artifacts.close()
    finally:
        target.close()


@pytest.mark.parametrize("defect", ["bad_json", "unknown_schema", "bad_cold_hash", "duplicate_json", "traversal"])
def test_invalid_legacy_never_publishes_or_deletes(tmp_path, defect):
    original, pack, archive, cold = formats(tmp_path)
    source = original
    if defect == "bad_json":
        original.write_bytes(b'{"truncated":')
    elif defect == "duplicate_json":
        original.write_bytes(b'{"id":1,"id":2}\n')
    elif defect == "unknown_schema":
        source = pack
        value = json.loads((pack/"map.json").read_text())
        (pack/"map.json").write_text(json.dumps(value | {"pack_schema": 999}))
    elif defect == "bad_cold_hash":
        source = cold
        header, data = cold.read_bytes().split(b"\n", 1)
        value = json.loads(header)
        cold.write_bytes(json.dumps(value | {"payload_blake2b": "0"*32}).encode()+b"\n"+data)
    elif defect == "traversal":
        source = archive
        with zipfile.ZipFile(archive, "a") as out:
            out.writestr("../escape", "bad")
    before = fingerprint(source)
    with pytest.raises(AppError):
        convert([source], tmp_path/"never.ccwa", timezone="UTC")
    assert fingerprint(source) == before and not (tmp_path/"never.ccwa").exists()
