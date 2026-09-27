# feature_ids: NFR-03, REC-01, REC-05
"""Duplicate-preserving transport headers, and a separate redacted record copy."""
from urllib.parse import unquote_plus
HOP_HEADERS = frozenset({b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
                         b"te", b"trailer", b"transfer-encoding", b"upgrade"})
PRIVATE_HEADERS = frozenset({b"authorization", b"proxy-authorization", b"x-api-key", b"api-key",
                            b"cookie", b"set-cookie", b"x-auth-token"})


def transport_headers(headers: list[tuple[bytes, bytes]], *, request: bool = False) -> list[tuple[bytes, bytes]]:
    nominated = {token.strip().lower() for key, value in headers if key.lower() == b"connection"
                 for token in value.split(b",")}
    excluded = HOP_HEADERS | nominated | ({b"host"} if request else set())
    result = [(key, value) for key, value in headers if key.lower() not in excluded]
    if request and not any(key.lower() == b"accept-encoding" for key, _ in result):
        result.append((b"Accept-Encoding", b"identity"))
    return result


def recording_headers(headers: list[tuple[bytes, bytes]]) -> list[list[str]]:
    return [[key.decode("latin1"), "[redacted]" if key.lower() in PRIVATE_HEADERS else value.decode("latin1")]
            for key, value in headers]


def recording_target(raw_path: bytes) -> str:
    path, separator, query = raw_path.decode("ascii").partition("?")
    if not separator:
        return path
    private = {"key", "api_key", "apikey", "api-key", "token", "access_token", "auth", "authorization", "signature", "secret"}
    result = []
    for pair in query.split("&"):
        key, equals, value = pair.partition("=")
        result.append(key+"=[redacted]" if unquote_plus(key).lower() in private else pair)
    return path+"?"+"&".join(result)
