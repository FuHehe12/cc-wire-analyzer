# feature_ids: REC-03, APP-04
"""Explicit offline migration command; never starts or edits the user's service."""
from ccwa.store.legacy import convert


def convert_legacy(inputs, output, *, timezone):
    return convert(inputs, output, timezone=timezone)
