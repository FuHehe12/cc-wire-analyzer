# feature_ids: PRO-02, REC-04
"""Bounded UTF-8 content sink. Entity publication grants snapshot visibility."""
import hashlib
import json

from ccwa.core.errors import AppError, bad_parameter
from ccwa.store.db import opened, transaction, canonical


def put_content(store, day, generation_id, ref, chunks):
    with opened(store._path(day)) as connection, transaction(connection):
        return write_content(connection, generation_id, ref, chunks)


def write_content(connection, generation_id, ref, chunks):
    required = {"part_id", "field", "utf8_bytes", "unicode_chars", "content_hash", "read_ref"}
    if not isinstance(ref, dict) or set(ref) != required:
        raise bad_parameter("content_ref", "invalid_reference")
    if type(ref["utf8_bytes"]) is not int or ref["utf8_bytes"] < 0:
        raise bad_parameter("content_ref", "invalid_length")
    existing = connection.execute("SELECT metadata_json FROM contents WHERE generation_id=? AND read_ref=?", (generation_id, ref["read_ref"])).fetchone()
    if existing:
        if json.loads(existing[0]) != ref:
            raise AppError("integrity_failed", details={"reason": "content_identity_conflict"})
        return ref
    connection.execute("INSERT INTO contents VALUES(?,?,?,NULL)", (generation_id, ref["read_ref"], canonical(ref)))
    sha, size, chars = hashlib.sha256(), 0, 0
    for number, chunk in enumerate(chunks):
        if not isinstance(chunk, bytes) or len(chunk) > 32768:
            raise bad_parameter("content_chunk", "invalid_chunk_size")
        try:
            text = chunk.decode("utf-8")
        except UnicodeError:
            raise bad_parameter("content_chunk", "invalid_utf8_boundary") from None
        if size+len(chunk) > ref["utf8_bytes"]:
            raise AppError("integrity_failed", details={"reason": "content_length"})
        connection.execute("INSERT INTO content_chunks VALUES(?,?,?,?,?,?,?,?)",
                           (generation_id, ref["read_ref"], number, chars, len(text), size, chunk, hashlib.sha256(chunk).hexdigest()))
        sha.update(chunk)
        size += len(chunk)
        chars += len(text)
    if sha.hexdigest() != ref["content_hash"] or size != ref["utf8_bytes"] or ref["unicode_chars"] not in (None, chars):
        raise AppError("integrity_failed", details={"reason": "content_hash_or_length"})
    return ref


def verify_content(connection, root, ref, check):
    """Verify a reused protocol value, including empty values and every chunk boundary."""
    key = root["generation_id"], ref["read_ref"]
    row = connection.execute("""SELECT metadata_json FROM contents
        WHERE generation_id=? AND read_ref=? AND published_revision<=?""", (*key, root["cache_revision"])).fetchone()
    if row is None or json.loads(row[0]) != ref:
        raise AppError("integrity_failed", details={"reason": "dangling_content_reference"})
    digest, size, chars = hashlib.sha256(), 0, 0
    rows = connection.execute("""SELECT * FROM content_chunks
        WHERE generation_id=? AND read_ref=? ORDER BY chunk_no""", key)
    for number, chunk in enumerate(rows):
        check()
        data = chunk["data"]
        if (chunk["chunk_no"] != number or chunk["char_offset"] != chars or chunk["byte_offset"] != size
                or hashlib.sha256(data).hexdigest() != chunk["sha256"]):
            raise AppError("integrity_failed", details={"reason": "content_chunk_hash"})
        try:
            length = len(data.decode("utf-8"))
        except UnicodeError:
            raise AppError("integrity_failed", details={"reason": "content_utf8"}) from None
        if chunk["char_length"] != length:
            raise AppError("integrity_failed", details={"reason": "content_range_missing"})
        digest.update(data)
        size += len(data)
        chars += length
    if size != ref["utf8_bytes"] or ref["unicode_chars"] not in (None, chars) or digest.hexdigest() != ref["content_hash"]:
        raise AppError("integrity_failed", details={"reason": "content_hash_or_length"})


def publish_content_refs(connection, generation_id, revision, payloads, *, verify_only=False):
    stack = list(payloads)
    seen = set()
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            if {"read_ref", "content_hash", "part_id", "field", "utf8_bytes"} <= value.keys():
                read_ref = value["read_ref"]
                if read_ref not in seen:
                    row = connection.execute("SELECT metadata_json,published_revision FROM contents WHERE generation_id=? AND read_ref=?",
                        (generation_id, read_ref)).fetchone()
                    if (row is None or json.loads(row[0]) != value
                            or verify_only and (row[1] is None or row[1] > revision)):
                        raise AppError("integrity_failed", details={"reason": "dangling_content_reference"})
                    if row[1] is None:
                        connection.execute("UPDATE contents SET published_revision=? WHERE generation_id=? AND read_ref=?",
                                       (revision, generation_id, read_ref))
                    seen.add(read_ref)
            else:
                stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)


def read_content(store, day, read_ref, generation_ref, offset_chars, length_chars):
    store.validate_ref(day, generation_ref)
    if type(offset_chars) is not int or offset_chars < 0 or (length_chars is not None and (type(length_chars) is not int or length_chars < 0)):
        raise AppError("range_invalid")
    if length_chars is not None and length_chars > 1024*1024:
        raise AppError("input_too_large", details={"field": "length_chars", "maximum": 1024*1024})
    with store._read_connection(day) as connection:
        row = connection.execute("SELECT metadata_json FROM contents WHERE generation_id=? AND read_ref=? AND published_revision<=?",
                                 (generation_ref["generation_id"], read_ref, generation_ref["cache_revision"])).fetchone()
        if row is None:
            raise AppError("not_found")
        metadata = json.loads(row[0])
        total = metadata["unicode_chars"]
        if total is None:
            total = connection.execute("SELECT COALESCE(MAX(char_offset+char_length),0) FROM content_chunks WHERE generation_id=? AND read_ref=?",
                                       (generation_ref["generation_id"], read_ref)).fetchone()[0]
        if offset_chars > total:
            raise AppError("range_invalid")
        length = min(65536, total-offset_chars) if length_chars is None else length_chars
        end = offset_chars+length
        if end > total:
            raise AppError("range_invalid")
        parts = []
        for chunk in connection.execute("""SELECT * FROM content_chunks WHERE generation_id=? AND read_ref=?
          AND char_offset<? AND char_offset+char_length>? ORDER BY chunk_no""", (generation_ref["generation_id"], read_ref, end, offset_chars)):
            if hashlib.sha256(chunk["data"]).hexdigest() != chunk["sha256"]:
                raise AppError("integrity_failed", details={"reason": "content_chunk_hash"})
            text = chunk["data"].decode("utf-8")
            parts.append(text[max(0, offset_chars-chunk["char_offset"]):min(chunk["char_length"], end-chunk["char_offset"])])
    text = "".join(parts)
    if len(text) != length:
        raise AppError("integrity_failed", details={"reason": "content_range_missing"})
    return {"text": text, "offset_chars": offset_chars, "length_chars": length, "total_chars": total,
            "truncated": end < total, "next_offset_chars": end if end < total else None, "content_hash": metadata["content_hash"]}
