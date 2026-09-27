# feature_ids: PRO-01, PRO-03
"""Select only structurally supported parsers and report conflicting evidence."""
from urllib.parse import urlsplit
from ccwa.protocol.dialects import provider_for
from ccwa.protocol.types import ProtocolSelection


def detect(exchange, request=None, response=None):
    path = urlsplit(exchange.path).path.rstrip("/")
    declared = next((value for suffix, value in (
        ("/chat/completions", "chat"), ("/messages/count_tokens", "messages"),
        ("/messages", "messages"), ("/responses", "responses")) if path.endswith(suffix)), None)
    strong = set()
    if isinstance(response, dict):
        kind = str(response.get("type", ""))
        if response.get("object") in ("chat.completion", "chat.completion.chunk") or "choices" in response:
            strong.add("chat")
        if response.get("object") == "response" or kind.startswith("response."):
            strong.add("responses")
        if kind in {"message", "message_start", "content_block_start", "content_block_delta", "message_stop"}:
            strong.add("messages")
    request_options = set()
    if isinstance(request, dict):
        if isinstance(request.get("input"), (str, list)):
            request_options.add("responses")
        if isinstance(request.get("messages"), list):
            request_options.update({"messages", "chat"})
            if "system" in request:
                request_options = {"messages"}
    evidence = (["path:" + declared] if declared else [])
    evidence += ["response_structure:" + p for p in sorted(strong)]
    conflicts = []
    protocol = None
    if len(strong) == 1:
        protocol = next(iter(strong))
        if declared and declared != protocol:
            conflicts.append("path_structure_conflict")
        if request_options and protocol not in request_options:
            conflicts.append("request_response_structure_conflict")
    elif len(strong) > 1:
        conflicts.append("ambiguous_response_structure")
    elif declared in request_options:
        protocol = declared
        evidence.append("request_structure:" + protocol)
    elif len(request_options) == 1:
        protocol = next(iter(request_options))
        evidence.append("request_structure:" + protocol)
        if declared and declared != protocol:
            conflicts.append("path_structure_conflict")
    provider, vendor_evidence = provider_for(exchange.upstream, response)
    if vendor_evidence:
        evidence.append(vendor_evidence)
    return ProtocolSelection(protocol, provider, "structural" if protocol else "unresolved",
                             tuple(evidence), tuple(conflicts))
