# feature_ids: REC-01, REC-05, NFR-03
"""Headers hidden from recording copies, independent of transport."""

PRIVATE_HEADER_NAMES = frozenset({
    "authorization", "proxy-authorization", "x-api-key", "api-key", "cookie", "set-cookie",
    "x-auth-token", "x-goog-api-key", "x-amz-security-token", "x-dashscope-api-key",
    "chatgpt-account-id", "openai-organization", "openai-project", "x-opencode-org-id",
})
