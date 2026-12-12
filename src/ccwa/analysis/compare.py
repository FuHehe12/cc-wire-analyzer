# feature_ids: TOOL-03
"""Exact character differences, narrowly registered variable normalization."""
import re
import unicodedata

from ccwa.analysis.errors import UUID, HEX
from ccwa.analysis.alignment import aligned, ALGORITHM
from ccwa.analysis.normalization import Reader

NORMALIZATION_VERSION = "prompt-variables-1"
DATE = re.compile(r"\b[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2}))?\b")
CONFUSABLES = dict(zip("АВЕКМНОРСТХаеорсхуΙΟΡΧορχ０１２３４５６７８９", "ABEKMHOPCTXaeopcxyIOPXopx0123456789"))


def normalize(text):
    text = DATE.sub("<date>", text)
    text = UUID.sub("<uuid>", text)
    return HEX.sub("<hex>", text)


SPECIAL_CANDIDATES = re.compile(r"[^\x20-\x7e\n\t]")


def special_characters(text, side):
    for match in SPECIAL_CANDIDATES.finditer(text):
        offset, char = match.start(), match.group()
        category = unicodedata.category(char)
        if category in ("Cf", "Cc", "Zl", "Zp") and char not in "\n\t" or char in CONFUSABLES or (char.isspace() and char not in " \n\t"):
            yield {"side": side, "offset_chars": offset, "character": char, "code_point": f"U+{ord(char):04X}",
                   "name": unicodedata.name(char, "CONTROL"), "looks_like": CONFUSABLES.get(char)}


def compare(a, b, *, normalize_variables=True):
    equal = a == b
    limits = set()
    changes = list(aligned(Reader(lambda start, n: a[start:start+n], len(a)), Reader(lambda start, n: b[start:start+n], len(b)), limits=limits))
    return {"raw_equal": equal, "normalized_equal": normalize(a) == normalize(b) if normalize_variables else equal,
            "normalization_version": NORMALIZATION_VERSION, "algorithm": ALGORITHM, "changes": changes, "alignment_limits": sorted(limits),
            "special_characters": [*special_characters(a, "a"), *special_characters(b, "b")]}
