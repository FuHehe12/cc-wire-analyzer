# feature_ids: REC-03, REC-04
"""Write reconstructed bodies and full old records without invented arrival facts."""
import hashlib
from uuid import uuid5, NAMESPACE_URL

from ccwa.store.db import transaction, canonical, digest, now_us
from ccwa.store.raw import fact_digest


def append(day, key, ingest, record, stamp, input_digest, number, timezone):
    old_request, old_response = record.get("request") or {}, record.get("response") or {}
    request = old_request.get("body")
    response = dict(old_response)
    if "content_blocks" in response:
        response["content"] = response["content_blocks"]
    response.setdefault("type", "message")
    response.setdefault("role", "assistant")
    bodies = {"request": canonical(request).encode("utf-8"), "response": canonical(response).encode("utf-8")}
    original = canonical(record).encode("utf-8")
    limits = {"reason": "from_0.4", "http_bytes": "not_recorded", "arrival_times": "not_recorded",
        "request": "reconstructed_json", "response": "saved_parsed_fields", "source_timezone": timezone}
    connection, eid = day.connection, str(key.exchange_id)
    watermark = day.watermark
    prepared = {direction: [(offset, day.codec.prepare(data[offset:offset+65536], "legacy", direction, offset, watermark))
        for offset in range(0, len(data), 65536)] for direction, data in bodies.items()}
    with transaction(connection):
        seq = watermark+1
        previous = connection.execute("SELECT * FROM commits ORDER BY commit_seq DESC LIMIT 1").fetchone()
        chain = b"" if previous is None else digest([previous["commit_seq"], previous["committed_utc_us"], previous["previous_digest"].hex(), previous["batch_digest"].hex()])
        connection.execute("INSERT INTO commits VALUES(?,?,?,?)", (seq, now_us(), chain, b""))
        run = str(uuid5(NAMESPACE_URL, "legacy-run:"+input_digest))
        # Zero is a storage sentinel required by the v1 physical schema, not a
        # measured clock. record() hides it and there are no arrival rows.
        connection.execute("INSERT OR IGNORE INTO capture_runs VALUES(?,?,0,'legacy-0.4',?)", (run, stamp, seq))
        connection.execute("INSERT INTO exchanges VALUES(?,?,?,?,NULL,NULL,NULL,?,0,?,?,?,?,?,?)",
            (eid, ingest, run, "legacy", stamp, str(record.get("method", "POST")),
             str(record.get("path", "/v1/messages")).split("?", 1)[0], "legacy:unknown", None, None, seq))
        headers = [(name, value) for name, value in (old_request.get("headers_safe") or {}).items()
                   if name.lower() not in {"content-type", "content-encoding", "content-length"}]
        day._headers(eid, "request", (*headers, ("content-type", "application/json")), seq)
        day._headers(eid, "response", (("content-type", "application/json"),), seq)
        status = old_response.get("status")
        status = status if type(status) is int and 100 <= status <= 599 else None
        connection.execute("INSERT INTO lifecycle_events VALUES(?,1,'exchange_end',?,NULL,?,?)", (eid, stamp,
            canonical({"status_code": status, "transport_end": "normal" if status is not None else None,
                "observed": {"request": None, "response": None}, "legacy": limits}), seq))
        for direction, chunks in prepared.items():
            for offset, chunk in chunks:
                length = min(65536, len(bodies[direction])-offset)
                values = [eid, direction, offset, length, day.codec.insert(chunk, seq), 0]
                connection.execute("INSERT INTO body_ranges VALUES(?,?,?,?,?,?,?,?)", (*values, digest(values), seq))
        connection.execute("INSERT INTO legacy_records VALUES(?,?,?,?,?,?,?)", (eid, bytes.fromhex(input_digest), number,
            original, hashlib.sha256(original).digest(), canonical(limits), seq))
        connection.execute("UPDATE commits SET batch_digest=? WHERE commit_seq=?", (fact_digest(connection, seq), seq))
    return bodies


def verify_record(day, key, record, input_digest, number):
    row = day.connection.execute("SELECT * FROM legacy_records WHERE exchange_id=?", (str(key.exchange_id),)).fetchone()
    original = canonical(record).encode("utf-8")
    if row is None or row["canonical_record_bytes"] != original or row["canonical_sha256"] != hashlib.sha256(original).digest() or row["input_file_sha256"] != bytes.fromhex(input_digest) or row["input_record_no"] != number:
        from ccwa.core.errors import AppError
        raise AppError("integrity_failed", details={"reason": "legacy_record_changed"})
