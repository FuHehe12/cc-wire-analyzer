# feature_ids: APP-01, TOOL-02, NFR-03
"""One explicit TLS trust policy for forwarding, model calls and updates."""
import ssl
import sys


def tls_context():
    if sys.platform == "darwin":
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    # CPython on Windows loads system CA certificates, including managed roots.
    return ssl.create_default_context()
