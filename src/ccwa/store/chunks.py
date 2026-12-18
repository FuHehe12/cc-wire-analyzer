# feature_ids: REC-02, REC-04
"""64 KiB zstd blocks, bounded same-day dictionaries and verified selective reads."""
from __future__ import annotations

from collections import OrderedDict
import hashlib

from ccwa.core.errors import AppError


def prepare_messages(connection, codec, messages, watermark):
    """Coalesce tiny arrivals into physical blocks without coalescing arrival facts."""
    groups, lines, output, cache = {}, {}, {}, {}
    for index, (kind, handle, data) in enumerate(messages):
        eid = str(handle.key.exchange_id)
        if kind == "begin":
            lines[eid] = data["meta"].line_id
        elif kind == "body":
            groups.setdefault((eid, data["direction"]), []).append((index, data))
    for (eid, direction), arrivals in groups.items():
        if eid not in lines:
            row = connection.execute("SELECT line_id FROM exchanges WHERE exchange_id=?", (eid,)).fetchone()
            if row is None:
                raise AppError("integrity_failed", details={"reason": "body_without_start"})
            lines[eid] = row[0]
        joined = b"".join(data["bytes"] for _, data in arrivals)
        origin = arrivals[0][1]["offset"]
        blocks = []
        for offset in range(0, len(joined), 65536):
            raw = joined[offset:offset+65536]
            key = (hashlib.sha256(raw).digest(), raw)
            if key not in cache:
                cache[key] = codec.prepare(raw, lines[eid], direction, origin+offset, watermark)
            blocks.append(cache[key])
        cursor = 0
        for index, data in arrivals:
            if data["offset"] != origin+cursor:
                raise AppError("integrity_failed", details={"reason": "noncontiguous_arrival"})
            consumed = 0
            output[index] = []
            while consumed < len(data["bytes"]):
                chunk_offset = cursor % 65536
                count = min(65536-chunk_offset, len(data["bytes"])-consumed)
                output[index].append((consumed, count, chunk_offset, blocks[cursor//65536]))
                cursor += count
                consumed += count
    return output


class ChunkCodec:
    def __init__(self, connection, *, cache_bytes=16 * 1024 * 1024):
        self.connection = connection
        self.cache = OrderedDict()
        self.cache_bytes = cache_bytes
        self.cached_size = 0
        self.decoded_blocks = 0

    def decode(self, chunk_id: int, seen=()) -> bytes:
        if chunk_id in seen or len(seen) > 4:
            raise AppError("integrity_failed", details={"reason": "dictionary_cycle_or_depth"})
        # Facts are append-only. A block is verified before entering this read-scoped cache.
        if chunk_id in self.cache:
            self.cache.move_to_end(chunk_id)
            return self.cache[chunk_id]
        row = self.connection.execute("SELECT * FROM body_chunks WHERE chunk_id=?", (chunk_id,)).fetchone()
        if row is None or row["codec"] not in ("zstd", "zstd_dict") or row["codec_version"] != 1:
            raise AppError("integrity_failed", details={"reason": "chunk_metadata"})
        encoded = row["stored_bytes"]
        if hashlib.sha256(encoded).digest() != row["stored_sha256"]:
            raise AppError("integrity_failed", details={"reason": "stored_chunk_hash", "chunk_id": chunk_id})
        import zstandard as zstd
        dictionary = None
        depth = 0
        if row["dictionary_chunk_id"] is not None:
            parent = self.connection.execute("SELECT dependency_depth,commit_seq FROM body_chunks WHERE chunk_id=?",
                                             (row["dictionary_chunk_id"],)).fetchone()
            if parent is None or parent["commit_seq"] >= row["commit_seq"]:
                raise AppError("integrity_failed", details={"reason": "dictionary_not_committed"})
            depth = parent["dependency_depth"] + 1
            dictionary = zstd.ZstdCompressionDict(self.decode(row["dictionary_chunk_id"], (*seen, chunk_id)),
                                                   dict_type=zstd.DICT_TYPE_RAWCONTENT)
        if depth != row["dependency_depth"] or depth > 4 or not 0 < row["raw_len"] <= 65536:
            raise AppError("integrity_failed", details={"reason": "chunk_limits"})
        try:
            raw = zstd.ZstdDecompressor(dict_data=dictionary).decompress(encoded, max_output_size=65536)
        except zstd.ZstdError:
            raise AppError("integrity_failed", details={"reason": "zstd_decode"}) from None
        self.decoded_blocks += 1
        if len(raw) != row["raw_len"] or hashlib.sha256(raw).digest() != row["raw_sha256"]:
            raise AppError("integrity_failed", details={"reason": "raw_chunk_hash", "chunk_id": chunk_id})
        while self.cache and self.cached_size + len(raw) > self.cache_bytes:
            _, evicted = self.cache.popitem(last=False)
            self.cached_size -= len(evicted)
        if len(raw) <= self.cache_bytes:
            self.cache[chunk_id] = raw
            self.cached_size += len(raw)
        return raw

    def prepare(self, raw: bytes, line_id: str, direction: str, offset: int, watermark: int):
        sha = hashlib.sha256(raw).digest()
        for row in self.connection.execute("SELECT chunk_id FROM body_chunks WHERE raw_sha256=? AND raw_len=? ORDER BY chunk_id",
                                           (sha, len(raw))):
            if self.decode(row[0]) == raw:
                return {"existing": row[0]}
        import zstandard as zstd
        standalone = zstd.ZstdCompressor(level=3).compress(raw)
        result = {"codec": "zstd", "dictionary_chunk_id": None, "dependency_depth": 0,
                  "raw_len": len(raw), "stored_bytes": standalone, "raw_sha256": sha}
        # Walk newest committed blocks first. Many ranges may share one block.
        candidates = self.connection.execute("""SELECT c.chunk_id,c.dependency_depth FROM body_chunks c
          WHERE c.raw_len BETWEEN ? AND ? AND c.dependency_depth<4 AND c.commit_seq<=?
          AND EXISTS(SELECT 1 FROM body_ranges r JOIN exchanges e ON e.exchange_id=r.exchange_id
                     WHERE r.chunk_id=c.chunk_id AND r.direction=? AND e.line_id=?
                     AND ABS(r.body_offset/65536-?)<=2)
          ORDER BY c.commit_seq DESC,c.chunk_id DESC LIMIT 4""",
          (int(len(raw)*.75), int(len(raw)*1.25), watermark, direction, line_id, offset//65536)).fetchall()
        for candidate in candidates:
            dictionary = zstd.ZstdCompressionDict(self.decode(candidate["chunk_id"]), dict_type=zstd.DICT_TYPE_RAWCONTENT)
            encoded = zstd.ZstdCompressor(level=3, dict_data=dictionary).compress(raw)
            if len(encoded) + 64 <= len(standalone) and len(encoded) <= len(standalone)*.95 and len(encoded) < len(result["stored_bytes"]):
                result.update(codec="zstd_dict", dictionary_chunk_id=candidate["chunk_id"],
                              dependency_depth=candidate["dependency_depth"]+1, stored_bytes=encoded)
        result["stored_sha256"] = hashlib.sha256(result["stored_bytes"]).digest()
        return result

    def insert(self, prepared, commit_seq):
        if "existing" in prepared:
            return prepared["existing"]
        return self.connection.execute("""INSERT INTO body_chunks(codec,codec_version,dictionary_chunk_id,
          dependency_depth,raw_len,stored_bytes,raw_sha256,stored_sha256,commit_seq)
          VALUES(?,1,?,?,?,?,?,?,?)""", (prepared["codec"], prepared["dictionary_chunk_id"],
          prepared["dependency_depth"], prepared["raw_len"], prepared["stored_bytes"],
          prepared["raw_sha256"], prepared["stored_sha256"], commit_seq)).lastrowid
