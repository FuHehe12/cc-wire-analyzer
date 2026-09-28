# feature_ids: REC-03, NFR-07
"""Bounded, read-only readers for 0.4 JSONL, pack, archive and cold storage."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import stat
import tempfile
import zipfile

from ccwa.core.errors import AppError
from ccwa.store.bundle import file_hash

MAX_RECORD = 64*1024*1024
MAX_TOTAL = 20*1024*1024*1024
PACK_FILES = {"map.json", "skel.jsonl", "blobs.zst", "idx.jsonl.zst", "manifest.json"}


def invalid(reason):
    raise AppError("integrity_failed", details={"reason": "legacy_"+reason})


def parse(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                invalid("duplicate_key")
            result[key] = value
        return result
    try:
        return json.loads(data, object_pairs_hook=pairs, parse_constant=lambda value: invalid("nonfinite"))
    except (ValueError, UnicodeError, RecursionError):
        invalid("invalid_json")


def fingerprint(path):
    path = Path(path)
    if path.is_symlink():
        invalid("symlink")
    if path.is_dir():
        files = sorted(path.iterdir())
        if not files or any(not item.is_file() or item.is_symlink() or item.name not in PACK_FILES for item in files):
            invalid("pack_members")
        items = [{"name": item.name, "bytes": item.stat().st_size, "sha256": file_hash(item)} for item in files]
        encoded = json.dumps(items, sort_keys=True, separators=(",", ":")).encode()
        return {"format": "pack", "sha256": hashlib.sha256(encoded).hexdigest(), "files": items}
    if not path.is_file() or path.stat().st_size > MAX_TOTAL:
        invalid("input_file")
    return {"format": path.suffix.lstrip("."), "sha256": file_hash(path), "bytes": path.stat().st_size}


def json_lines(stream):
    while True:
        line = stream.readline(MAX_RECORD+1)
        if not line:
            return
        if len(line) > MAX_RECORD:
            raise AppError("input_too_large")
        record = parse(line)
        if not isinstance(record, dict):
            invalid("record_object_required")
        yield record


def pack_records(root, *, raw_blobs=False):
    mapping = root/"map.json"
    if mapping.stat().st_size > MAX_RECORD:
        raise AppError("input_too_large")
    value = parse(mapping.read_bytes())
    if value.get("pack_schema") != 1:
        invalid("pack_schema")
    blobs, lines = value.get("blobs"), value.get("lines")
    if not isinstance(blobs, list) or not isinstance(lines, list) or len(lines) > 1_000_000:
        invalid("pack_index")
    entries, offset = [], 0
    for blob in blobs:
        entry = [offset, blob, blob] if raw_blobs else blob
        if not isinstance(entry, list) or len(entry) != 3 or any(type(n) is not int or n < 0 for n in entry) or entry[2] > MAX_RECORD:
            invalid("blob_index")
        entries.append(entry)
        if raw_blobs:
            offset += blob
    import zstandard as zstd
    with (root/("blobs.raw" if raw_blobs else "blobs.zst")).open("rb") as pool, (root/"skel.jsonl").open("rb") as skeleton:
        pool_size, skeleton_size = pool.seek(0, 2), skeleton.seek(0, 2)
        expected_offset = 0
        for position in lines:
            if not isinstance(position, list) or len(position) != 2 or any(type(n) is not int or n < 0 for n in position):
                invalid("line_index")
            at, length = position
            if at != expected_offset or length > MAX_RECORD or at+length > skeleton_size:
                invalid("line_range")
            expected_offset = at+length
            skeleton.seek(at)
            record = parse(skeleton.read(length))
            if not isinstance(record, dict):
                invalid("record_object_required")
            body = (record.get("request") or {}).get("body")
            if isinstance(body, dict):
                for field in ("system", "tools", "messages"):
                    ref = body.get(field)
                    if not isinstance(ref, dict) or "$cas" not in ref:
                        continue
                    if set(ref) != {"$cas"} or not isinstance(ref["$cas"], list):
                        invalid("cas_reference")
                    items, size = [], 0
                    for index in ref["$cas"]:
                        if type(index) is not int or not 0 <= index < len(entries):
                            invalid("blob_reference")
                        start, compressed, raw_length = entries[index]
                        if compressed > MAX_RECORD or start+compressed > pool_size:
                            invalid("blob_range")
                        size += raw_length
                        if size > MAX_RECORD:
                            raise AppError("input_too_large")
                        pool.seek(start)
                        data = pool.read(compressed)
                        if not raw_blobs:
                            try:
                                data = zstd.ZstdDecompressor().decompress(data, max_output_size=raw_length)
                            except zstd.ZstdError:
                                invalid("blob_compression")
                        if len(data) != raw_length:
                            invalid("blob_length")
                        items.append(parse(data))
                    body[field] = items
            yield record
        if expected_offset != skeleton_size or value.get("count", len(lines)) != len(lines):
            invalid("record_count")


def cold_extract(source, root):
    import zstandard as zstd
    with source.open("rb") as stream:
        header = stream.readline(1024*1024+1)
        if len(header) > 1024*1024:
            raise AppError("input_too_large")
        manifest = parse(header)
        parts = manifest.get("parts")
        if manifest.get("cold_schema") != 1 or not isinstance(parts, list) or len(parts) != 4:
            invalid("cold_schema")
        expected = ["map.json", "skel.jsonl", "blobs.raw", "idx.jsonl.zst"]
        if any(not isinstance(p, list) or len(p) != 2 or p[0] != name or type(p[1]) is not int or p[1] < 0 for p, name in zip(parts, expected)):
            invalid("cold_parts")
        length = sum(p[1] for p in parts)
        if length > MAX_TOTAL or length != manifest.get("payload_bytes"):
            invalid("cold_length")
        digest = hashlib.blake2b(digest_size=16)
        try:
            with zstd.ZstdDecompressor(max_window_size=128*1024).stream_reader(stream) as reader:
                for name, size in parts:
                    with (root/name).open("xb") as output:
                        while size:
                            block = reader.read(min(size, 1024*1024))
                            if not block:
                                invalid("cold_truncated")
                            output.write(block)
                            digest.update(block)
                            size -= len(block)
                if reader.read(1):
                    invalid("cold_trailing_bytes")
        except zstd.ZstdError:
            invalid("cold_compression")
        if digest.hexdigest() != manifest.get("payload_blake2b"):
            invalid("cold_checksum")


@contextmanager
def records(path):
    path = Path(path)
    if path.is_dir():
        yield pack_records(path)
    elif path.suffix == ".jsonl":
        with path.open("rb") as stream:
            yield json_lines(stream)
    else:
        with tempfile.TemporaryDirectory(prefix="ccwa-legacy-input-") as directory:
            root = Path(directory)
            if path.suffix == ".ccwz":
                cold_extract(path, root)
                yield pack_records(root, raw_blobs=True)
            elif path.suffix == ".ccwa":
                with zipfile.ZipFile(path) as archive:
                    members = archive.infolist()
                    if len(members) > len(PACK_FILES) or sum(m.file_size for m in members) > MAX_TOTAL:
                        raise AppError("input_too_large")
                    seen = set()
                    for member in members:
                        if member.filename not in PACK_FILES or member.filename in seen or member.flag_bits & 1 or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG):
                            invalid("archive_member")
                        seen.add(member.filename)
                        with archive.open(member) as source, (root/member.filename).open("xb") as output:
                            while block := source.read(1024*1024):
                                output.write(block)
                    if not {"map.json", "skel.jsonl", "blobs.zst"} <= seen:
                        invalid("archive_members_missing")
                yield pack_records(root)
            else:
                invalid("unsupported_format")
