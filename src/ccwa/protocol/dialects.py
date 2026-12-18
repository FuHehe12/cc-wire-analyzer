# feature_ids: PRO-03
"""Registered dialect policies, never inferred from arbitrary prompt text."""
from dataclasses import dataclass
from urllib.parse import urlsplit

DIALECT_VERSION = "2026-12-18.2"
DOMAINS = {
    "anthropic": ("anthropic.com",), "openai": ("openai.com", "chatgpt.com"),
    "deepseek": ("deepseek.com",), "qwen": ("dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com"),
    "zhipu": ("bigmodel.cn", "api.z.ai"), "kimi": ("moonshot.cn", "moonshot.ai"),
    "opencode": ("opencode.ai",),
    "minimax": ("minimax.io", "minimax.chat"), "openrouter": ("openrouter.ai",),
}


@dataclass(frozen=True)
class DialectProfile:
    provider: str | None = None
    reasoning_fields: tuple[str, ...] = ()
    arguments_mode: str = "append"
    text_mode: str = "append"
    think_tag: str | None = None
    usage_mode: str = "snapshot"


def provider_for(upstream, prefix=None):
    host = (urlsplit(upstream).hostname or "").lower()
    for name, domains in DOMAINS.items():
        if any(host == domain or host.endswith("." + domain) for domain in domains):
            return name, "upstream_domain:" + host
    if isinstance(prefix, dict) and prefix.get("system_fingerprint") == "fp_ollama":
        return "ollama", "registered_feature:system_fingerprint=fp_ollama"
    return None, None


def resolve(selection):
    provider = selection.provider
    fields = {
        "deepseek": ("reasoning_content",), "qwen": ("reasoning_content",),
        "zhipu": ("reasoning_content",), "kimi": ("reasoning_content",),
        "opencode": ("reasoning_content", "reasoning"),
        "minimax": ("reasoning_content", "reasoning_details"),
        "openrouter": ("reasoning", "reasoning_details"), "ollama": ("reasoning",),
    }.get(provider, ())
    return DialectProfile(provider, fields, "replace" if provider == "ollama" else "append",
                          "unverified" if provider == "minimax" else "append",
                          "think" if provider == "minimax" else None,
                          "cumulative" if selection.protocol == "messages" else "snapshot")
