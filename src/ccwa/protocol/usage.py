# feature_ids: PRO-02, PRO-03
"""The only raw usage mapping. Counters are per-field samples, never summed blindly."""
from collections.abc import Mapping
from ccwa.protocol.types import Usage


def _flatten(value, path=""):
    for key, item in value.items():
        name = path + key
        if isinstance(item, Mapping):
            yield from _flatten(item, name + ".")
        else:
            yield name, item


def normalize_usage(samples, protocol, profile):
    raw, anomalies = {}, []
    for sample in samples:
        # Count requests estimate a future input, never the usage of a model reply.
        if sample.mode == "estimate":
            continue
        for key, value in _flatten(sample.value):
            if sample.mode not in {"snapshot", "cumulative", "delta"}:
                anomalies.append("unknown_sample_mode")
                continue
            if sample.mode == "delta" and type(value) is int and type(raw.get(key, 0)) is int:
                value += raw.get(key, 0)
            elif sample.mode == "cumulative" and type(value) is int and type(raw.get(key)) is int:
                if value < raw[key]:
                    anomalies.append("decreasing_counter:" + key)
            raw[key] = value

    def take(*names):
        values = []
        for name in names:
            if name not in raw:
                continue
            value = raw[name]
            if type(value) is not int or value < 0:
                anomalies.append("invalid_counter:" + name)
                return None
            values.append(value)
        if len(set(values)) > 1:
            anomalies.append("conflicting_aliases:" + ",".join(names))
            return None
        return values[0] if values else None

    if protocol == "messages":
        uncached = take("input_tokens")
        read = take("cache_read_input_tokens")
        write = take("cache_creation_input_tokens")
        output = take("output_tokens")
        reasoning = take("output_tokens_details.reasoning_tokens", "thinking_tokens")
        total = sum((uncached, read, write)) if all(v is not None for v in (uncached, read, write)) else None
        detail = [take("cache_creation.ephemeral_5m_input_tokens"), take("cache_creation.ephemeral_1h_input_tokens")]
        if write is not None and all(v is not None for v in detail) and sum(detail) != write:
            anomalies.append("cache_write_detail_mismatch")
    else:
        prefix = "prompt" if protocol == "chat" else "input"
        suffix = "completion" if protocol == "chat" else "output"
        total, output = take(prefix + "_tokens"), take(suffix + "_tokens")
        read_names = [prefix + "_tokens_details.cached_tokens"]
        if profile.provider in {"deepseek", "qwen", "zhipu", "kimi", "openrouter", "ollama"}:
            read_names.append("cached_tokens")
        if profile.provider == "deepseek":
            read_names.append("prompt_cache_hit_tokens")
        read = take(*read_names)
        write = take(prefix + "_tokens_details.cache_write_tokens", "cache_write_tokens")
        reasoning = take(suffix + "_tokens_details.reasoning_tokens")
        # Cache-write is an observed extension, its overlap semantics are unknown.
        # Standard cached_tokens is a subset of total; missing is not presumed 0.
        uncached = total - read if total is not None and read is not None and write in (None, 0) else None
        miss = take("prompt_cache_miss_tokens") if profile.provider == "deepseek" else None
        if miss is not None:
            if uncached is not None and miss != uncached:
                anomalies.append("cache_miss_mismatch")
                uncached = None
            elif total is not None and read is not None and miss + read == total:
                uncached = miss
        reported_total = take("total_tokens")
        if reported_total is not None and total is not None and output is not None and reported_total != total + output:
            anomalies.append("total_tokens_mismatch")
        if uncached is not None and uncached < 0:
            anomalies.append("negative_derived_input")
            uncached = None
    if reasoning is not None and output is not None and reasoning > output:
        anomalies.append("reasoning_exceeds_output")
    return Usage(uncached, total, output, read, write, reasoning, tuple(samples),
                 f"{protocol}:{profile.provider or 'standard'}:{profile.usage_mode}:v1",
                 tuple(dict.fromkeys(anomalies)))


def aggregate_cache_rate(usages):
    rows = [u for u in usages if u.input_total is not None and u.cache_read is not None and not u.anomalies]
    numerator = sum(u.cache_read for u in rows)
    denominator = sum(u.input_total for u in rows)
    return {"numerator": numerator, "denominator": denominator, "records": len(rows),
            "rate": numerator / denominator if denominator else None}
