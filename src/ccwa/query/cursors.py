# feature_ids: APP-04, NFR-07, NFR-11
"""Boot-local signed cursors bind operation, frozen context, position and budget."""
import base64
import hashlib
import hmac
import json
import secrets
import time

from ccwa.core.errors import AppError, ErrorAction


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


class Cursors:
    def __init__(self, *, clock=time.time, secret=None):
        self.clock = clock
        self.secret = secret or secrets.token_bytes(32)

    def encode(self, operation, snapshot_id, position, *, params, expires_at, budget):
        payload = {"o": operation, "s": snapshot_id, "p": position,
                   "h": hashlib.sha256(canonical(params)).hexdigest(), "e": expires_at, "b": budget}
        encoded = base64.urlsafe_b64encode(canonical(payload)).rstrip(b"=")
        signature = hmac.new(self.secret, encoded, hashlib.sha256).digest()
        return (encoded + b"." + base64.urlsafe_b64encode(signature).rstrip(b"=")).decode("ascii")

    def decode(self, token, operation):
        try:
            if not isinstance(token, str) or len(token) > 8192:
                raise ValueError
            payload, signature = token.encode("ascii").split(b".")
            signature = base64.b64decode(signature + b"=" * (-len(signature) % 4), altchars=b"-_", validate=True)
            if not hmac.compare_digest(signature, hmac.new(self.secret, payload, hashlib.sha256).digest()):
                raise ValueError
            value = json.loads(base64.b64decode(payload + b"=" * (-len(payload) % 4), altchars=b"-_", validate=True))
            if set(value) != {"o", "s", "p", "h", "e", "b"} or not isinstance(value["e"], (int, float)):
                raise ValueError
        except (ValueError, TypeError, UnicodeError):
            raise AppError("bad_parameter", details={"field": "cursor", "reason": "invalid_cursor"},
                           action=ErrorAction("restart_query")) from None
        if value["e"] <= self.clock():
            raise AppError("cursor_expired")
        if value["o"] != operation:
            raise AppError("cursor_mismatch")
        return value

    @staticmethod
    def verify(value, params, budget):
        if value["h"] != hashlib.sha256(canonical(params)).hexdigest() or value["b"] != budget:
            raise AppError("cursor_mismatch")
