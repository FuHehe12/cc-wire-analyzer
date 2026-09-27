# feature_ids: TOOL-07
"""Literal and phrase-AND matching with original Unicode scalar positions."""
from ccwa.core.errors import bad_parameter

SEARCH_VERSION = "unicode-trigram-1"


def terms(query, mode):
    if not isinstance(query, str) or not query or len(query) > 1024:
        raise bad_parameter("q", "one_to_1024_characters")
    if mode == "literal":
        return [query]
    if mode != "fts":
        raise bad_parameter("match", "unknown_mode")
    result, current, quoted = [], [], False
    for char in query:
        if char == '"':
            quoted = not quoted
            if not quoted and current:
                result.append("".join(current))
                current = []
        elif char.isspace() and not quoted:
            if current:
                result.append("".join(current))
                current = []
        else:
            current.append(char)
    if quoted:
        raise bad_parameter("q", "unterminated_phrase")
    if current:
        result.append("".join(current))
    if not result:
        raise bad_parameter("q", "empty_terms")
    return list(dict.fromkeys(result))


def folded(text):
    output, origins = [], []
    for index, char in enumerate(text):
        value = char.casefold()
        output.append(value)
        origins.extend([index]*len(value))
    return "".join(output), origins


def matches(text, query, mode="literal"):
    needles = terms(query, mode)
    source, mapping = (text, None) if mode == "literal" else folded(text)
    found = set()
    for needle in needles:
        needle = needle if mode == "literal" else needle.casefold()
        start, hits = 0, []
        while True:
            at = source.find(needle, start)
            if at < 0:
                break
            end = at+len(needle)
            hits.append((at, end) if mapping is None else (mapping[at], mapping[end-1]+1))
            start = at+1
        if not hits:
            return []
        found.update(hits)
    return sorted(found)


def pieces(chunks, size=4096):
    for value in chunks:
        for start in range(0, len(value), size):
            yield value[start:start+size]


def window_hits(text, needles, mode):
    """Merge bounded iterators; dense matches do not become an all-hit set."""
    import heapq
    source, mapping = (text, None) if mode == "literal" else folded(text)
    def hits(needle):
        start = 0
        while (at := source.find(needle, start)) >= 0:
            end = at+len(needle)
            yield (at, end) if mapping is None else (mapping[at], mapping[end-1]+1)
            start = at+1
    previous = None
    for hit in heapq.merge(*(hits(needle if mode == "literal" else needle.casefold()) for needle in needles)):
        if hit != previous:
            yield hit
            previous = hit


def streaming_matches(chunks, query, mode="literal", *, checkpoint=None):
    """FTS AND requires a replayable iterable/factory, then streams exact hits."""
    needles = terms(query, mode)
    factory = chunks if callable(chunks) else lambda: iter(chunks)
    if mode == "fts" and not callable(chunks) and iter(chunks) is chunks:
        raise bad_parameter("chunks", "fts_requires_replayable_source")
    folded_needles = [needle.casefold() for needle in needles]
    overlap = max(len(needle) for needle in folded_needles)+1
    if mode == "fts":
        unseen, tail = set(range(len(needles))), ""
        for text in pieces(factory()):
            if checkpoint:
                checkpoint()
            source = (tail+text).casefold()
            unseen = {i for i in unseen if folded_needles[i] not in source}
            if not unseen:
                break
            tail = (tail+text)[-overlap:]
        if unseen:
            return
    tail, offset, emitted_before = "", 0, 0
    for text in pieces(factory()):
        if checkpoint:
            checkpoint()
        combined, origin = tail+text, offset-len(tail)
        boundary = max(0, offset+len(text)-overlap)
        for start, end in window_hits(combined, needles, mode):
            if emitted_before <= origin+start < boundary:
                yield origin+start, origin+end
        emitted_before = boundary
        offset += len(text)
        tail = combined[-overlap:]
    for start, end in window_hits(tail, needles, mode):
        if offset-len(tail)+start >= emitted_before:
            yield offset-len(tail)+start, offset-len(tail)+end
