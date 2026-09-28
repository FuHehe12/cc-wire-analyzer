"""Bounded normalization agrees with the registered pure transformations."""
import pytest
from ccwa.analysis.compare import normalize
from ccwa.analysis.errors import display_message
from ccwa.analysis.normalization import Reader, normalized_chunks


@pytest.mark.parametrize("kind,normalize_fn", [("prompt", normalize), ("error", display_message)])
def test_normalization_cross_chunks_long_tokens_and_original_boundaries(kind, normalize_fn):
    values = ["2026-09-27", "2026-09-27T01:02:03.123456Z", "2026-09-27T01:02:03."+"1"*9000+"+08:00",
        "2026-09-27Tbad", "abcdef1234567890", "xabcdef1234567890", "123456", "1234567890123456",
        "01234567-89ab-cdef-0123-456789abcdef", "request-id="+"a"*10000, "request id  =  unknown",
        "请求 123456 空", "a"*10000, "g"+"a"*10000, "date\u200b2026-09-27"]
    for text in values:
        text = "!"*4093+text+"!"
        reader = Reader(lambda offset, length: text[offset:offset+length], len(text))
        assert "".join(normalized_chunks(reader, kind=kind)) == normalize_fn(text)
