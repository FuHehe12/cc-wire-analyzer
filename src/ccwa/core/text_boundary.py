# feature_ids: APP-04, TOOL-01, TOOL-02, TOOL-05, NFR-11
"""Unicode scalar offsets with UAX #29 extended-grapheme page ends."""
import regex
from ccwa.core.errors import AppError


def grapheme_end(text, limit, *, complete=True):
    end = 0
    for match in regex.finditer(r"\X", text):
        candidate = match.end()
        if candidate > limit or (candidate == len(text) and not complete):
            break
        end = candidate
    return end


def page_text(text, limit, *, complete=True):
    end = grapheme_end(text, limit, complete=complete)
    if text and limit and end == 0:
        raise AppError("input_too_large", details={"field": "length_chars", "reason": "minimum_grapheme_budget"})
    return text[:end]
