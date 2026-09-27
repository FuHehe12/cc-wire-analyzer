# feature_ids: TOOL-05
"""Exact error identity and separate display normalization; no fuzzy merging."""
import hashlib
import json
import re
from urllib.parse import urlsplit
import ipaddress

NORMALIZATION_VERSION = "error-display-1"
REQUEST_ID = re.compile(r"(?i)(request[-_ ]?id\s*[:=]\s*)[A-Za-z0-9_-]+")
UUID = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
HEX = re.compile(r"(?i)\b[0-9a-f]{16,}\b")
NUMBER = re.compile(r"\b[0-9]{6,}\b")


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def display_message(text):
    text = REQUEST_ID.sub(r"\1<request_id>", text)
    text = UUID.sub("<uuid>", text)
    text = HEX.sub("<hex>", text)
    return NUMBER.sub("<number>", text)


def gateway(upstream):
    host = urlsplit(upstream).hostname
    try:
        local = ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        local = host == "localhost"
    return host if local else None


class Errors:
    def __init__(self):
        self.groups = {}

    def add(self, row, category, http_status, message, parameters):
        exact = hashlib.sha256(message.encode("utf-8")).hexdigest()
        local = gateway(row["upstream"])
        key = (category, http_status, exact, local)
        group = self.groups.get(key)
        if group is None:
            group = {"group_id": "err_"+hashlib.sha256(canonical(key)).hexdigest()[:32],
                "category": category, "http_status": http_status, "raw_fingerprint": exact,
                "display_fingerprint": hashlib.sha256(display_message(message).encode()).hexdigest(),
                "normalization_version": NORMALIZATION_VERSION, "gateway_host": local,
                "count": 0, "first_seen": row["started_at"], "last_seen": row["started_at"],
                "session_ids": set(), "sample_step_ids": [], "request_kinds": {},
                "parameter_distribution": {}, "raw_message": message}
            self.groups[key] = group
        group["count"] += 1
        group["first_seen"] = min(group["first_seen"], row["started_at"])
        group["last_seen"] = max(group["last_seen"], row["started_at"])
        if row["session_id"]:
            group["session_ids"].add(row["session_id"])
        if len(group["sample_step_ids"]) < 5:
            group["sample_step_ids"].append(row["step_id"])
        group["request_kinds"][row["kind"]] = group["request_kinds"].get(row["kind"], 0)+1
        for name, value in parameters.items():
            values = group["parameter_distribution"].setdefault(name, {})
            encoded = canonical(value).decode()
            values[encoded] = values.get(encoded, 0)+1

    def result(self):
        result = []
        for original in self.groups.values():
            group = dict(original, session_ids=sorted(original["session_ids"]))
            distribution = []
            for name, values in sorted(group["parameter_distribution"].items()):
                missing = group["count"]-sum(values.values())
                distribution.append({"path": name, "values": [{"value": json.loads(value), "count": count} for value, count in sorted(values.items())],
                                     "missing": missing, "common": missing == 0 and len(values) == 1})
            group["parameter_distribution"] = distribution
            result.append(group)
        return sorted(result, key=lambda item: (-item["count"], item["group_id"]))
