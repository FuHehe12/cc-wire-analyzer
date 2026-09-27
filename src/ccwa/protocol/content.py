# feature_ids: PRO-02, PRO-04
"""Bounded UTF-8 content writes; no file or database ownership here."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable

from ccwa.protocol.types import ContentRef, ParseStop


def text_of(value) -> str:
    return value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def utf8_chunks(text: str, limit: int = 32768) -> Iterable[bytes]:
    if limit < 4:
        raise ValueError("UTF-8 chunk limit must be at least 4")
    # Slice characters first, so no intermediate encoding copies the entire field.
    for offset in range(0, len(text), max(1, limit // 4)):
        yield text[offset:offset + max(1, limit // 4)].encode("utf-8")


class MemoryContentSink:
    def __init__(self, maximum: int):
        self.maximum = maximum
        self.used = 0
        self.chunks: dict[str, tuple[bytes, ...]] = {}

    def put(self, ref: ContentRef, chunks: Iterable[bytes]) -> None:
        if ref.read_ref in self.chunks:
            return
        if self.used + ref.utf8_bytes > self.maximum:
            raise ParseStop("memory_budget_exceeded")
        self.chunks[ref.read_ref] = tuple(chunks)
        self.used += ref.utf8_bytes


def write_content(sink, part_id: str, field: str, value, chunk_size: int) -> ContentRef:
    text = text_of(value)
    digest, size = hashlib.sha256(), 0
    for chunk in utf8_chunks(text, chunk_size):
        digest.update(chunk)
        size += len(chunk)
    digest = digest.hexdigest()
    ref = ContentRef(part_id, field, size, len(text), digest,
                     f"{part_id}/{field}/{digest}")
    sink.put(ref, utf8_chunks(text, chunk_size))
    return ref
