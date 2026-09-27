# feature_ids: TOOL-03
"""Exact character differences, narrowly registered variable normalization."""
import re
import unicodedata

from ccwa.analysis.errors import UUID, HEX

NORMALIZATION_VERSION = "prompt-variables-1"
DATE = re.compile(r"\b[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2}))?\b")
CONFUSABLES = dict(zip("АВЕКМНОРСТХаеорсхуΙΟΡΧορχ０１２３４５６７８９", "ABEKMHOPCTXaeopcxyIOPXopx0123456789"))


def normalize(text):
    text = DATE.sub("<date>", text)
    text = UUID.sub("<uuid>", text)
    return HEX.sub("<hex>", text)


def special_characters(text, side):
    for offset, char in enumerate(text):
        category = unicodedata.category(char)
        if category in ("Cf", "Cc", "Zl", "Zp") and char not in "\n\t" or char in CONFUSABLES or (char.isspace() and char not in " \n\t"):
            yield {"side": side, "offset_chars": offset, "character": char, "code_point": f"U+{ord(char):04X}",
                   "name": unicodedata.name(char, "CONTROL"), "looks_like": CONFUSABLES.get(char)}


def compare(a, b, *, normalize_variables=True):
    equal = a == b
    changes = []
    if not equal:
        for offset in range(0, max(len(a), len(b)), 4096):
            first, second = a[offset:offset+4096], b[offset:offset+4096]
            if first == second:
                continue
            start, suffix = 0, 0
            while start < min(len(first), len(second)) and first[start] == second[start]:
                start += 1
            while suffix < min(len(first), len(second))-start and first[-1-suffix] == second[-1-suffix]:
                suffix += 1
            a0, b0 = min(offset, len(a))+start, min(offset, len(b))+start
            a1, b1 = min(offset+len(first), len(a))-suffix, min(offset+len(second), len(b))-suffix
            changes.append({"operation": "insert" if a0 == a1 else "delete" if b0 == b1 else "replace",
                "a_start": a0, "a_end": a1, "b_start": b0, "b_end": b1, "a_text": a[a0:a1], "b_text": b[b0:b1]})
    return {"raw_equal": equal, "normalized_equal": normalize(a) == normalize(b) if normalize_variables else equal,
            "normalization_version": NORMALIZATION_VERSION, "algorithm": "bounded_positional_v1", "changes": changes,
            "special_characters": [*special_characters(a, "a"), *special_characters(b, "b")]}
