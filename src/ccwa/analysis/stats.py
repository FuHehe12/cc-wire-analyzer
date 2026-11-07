# feature_ids: TOOL-07
"""Streaming aggregates keep denominators separate from unknown token values."""
from ccwa.core.errors import bad_parameter

DIMENSIONS = ("client", "protocol", "provider", "model", "status", "kind", "usage", "thread_id")
USAGE = ("input", "input_total", "output", "cache_read", "cache_write", "reasoning")


def empty_counts():
    return {"step_count": 0, "usage": {name: {"sum": None, "known": 0, "missing": 0} for name in USAGE}}


def add(counts, row):
    counts["step_count"] += 1
    for name in USAGE:
        item = counts["usage"][name]
        value = row["usage"].get(name)
        if value is None:
            item["missing"] += 1
        else:
            item["known"] += 1
            item["sum"] = (item["sum"] or 0)+value


class Statistics:
    def __init__(self, dimensions=("model",)):
        if not 1 <= len(dimensions) <= 3 or len(set(dimensions)) != len(dimensions) or set(dimensions)-set(DIMENSIONS):
            raise bad_parameter("group_by", "one_to_three_distinct_dimensions")
        self.dimensions = tuple(dimensions)
        self.groups = {}
        self.totals = empty_counts()
        self.missing = {name: 0 for name in dimensions}

    def add(self, row):
        values = []
        for name in self.dimensions:
            value = row.get(name)
            if name == "usage":
                usage = row["usage"]
                value = "complete" if usage.get("input_total") is not None and usage.get("output") is not None else "partial" if any(usage.get(field) is not None for field in USAGE) else "missing"
            if value is None:
                self.missing[name] += 1
            values.append(value)
        key = tuple(values)
        group = self.groups.setdefault(key, empty_counts())
        add(group, row)
        add(self.totals, row)

    def result(self):
        groups = [{"values": dict(zip(self.dimensions, key)), **value} for key, value in
                  sorted(self.groups.items(), key=lambda item: tuple((value is not None, str(value)) for value in item[0]))]
        return {"groups": groups, "totals": self.totals, "dimensions": list(self.dimensions),
                "denominators": {name: self.totals["usage"][name]["known"] for name in USAGE}, "missing_counts": self.missing}
