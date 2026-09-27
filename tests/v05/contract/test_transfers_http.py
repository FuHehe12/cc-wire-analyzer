"""Binary uploads are bounded, authenticated and independently idempotent per range."""
import hashlib
from uuid import uuid4
from urllib.parse import quote


def test_ui_chunk_upload_replay_and_conflict(server):
    data = b"synthetic bundle"*12000
    token = server.exchange()["ui_token"]
    key = str(uuid4())
    headers = {"Content-Type": "application/octet-stream", "Idempotency-Key": key,
        "Content-Range": f"bytes 0-{len(data)-1}/{len(data)}", "X-Chunk-SHA256": hashlib.sha256(data).hexdigest(),
        "X-Filename": quote("中文录制.ccwa", safe="")}
    assert server.request("POST", "/api/ui/uploads", content=data, headers=headers).status_code == 403
    headers["X-CCWA-UI-Token"] = token
    first = server.request("POST", "/api/ui/uploads", content=data, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["data"]["upload_id"] == key
    assert first.json()["data"]["filename"] == "中文录制.ccwa"
    again = server.request("POST", "/api/ui/uploads", content=data, headers=headers)
    assert again.status_code == first.status_code
    assert again.json()["data"] == first.json()["data"]
    headers["X-Chunk-SHA256"] = hashlib.sha256(b"x"*len(data)).hexdigest()
    conflict = server.request("POST", "/api/ui/uploads", content=b"x"*len(data), headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"
    assert server.request("GET", "/api/ui/downloads/"+key).status_code == 403
