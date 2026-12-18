# feature_ids: REC-01, REC-02, REC-04, NFR-04
"""Daily append-only facts and atomic batches. Public reads use frozen commit watermarks."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from ccwa.core.errors import AppError
from ccwa.store.chunks import ChunkCodec, prepare_messages
from ccwa.store.db import connect, transaction, integrity, schema_version, canonical, digest, now_us
from ccwa.store.schema import RAW_SCHEMA, FACT_TABLES
from ccwa.store.types import RawRead, safe_headers


def fact_digest(connection, seq):
    facts = []
    for table in FACT_TABLES:
        rows = connection.execute(f"SELECT * FROM {table} WHERE commit_seq=? ORDER BY rowid", (seq,))
        facts.append([table, [[value.hex() if isinstance(value, bytes) else value for value in row] for row in rows]])
    return digest(facts)


class FactStream:
    """Verify old read-only files in one ordered pass per factual table."""
    def __init__(self, connection):
        self.streams = [iter(connection.execute(f"SELECT * FROM {table} ORDER BY commit_seq,rowid"))
                        for table in FACT_TABLES]
        self.heads = [next(stream, None) for stream in self.streams]

    def digest(self, seq):
        facts = []
        for index, (table, stream) in enumerate(zip(FACT_TABLES, self.streams)):
            rows = []
            row = self.heads[index]
            if row is not None and row["commit_seq"] < seq:
                raise AppError("integrity_failed", details={"reason": "commit_chain", "commit_seq": seq})
            while row is not None and row["commit_seq"] == seq:
                rows.append([value.hex() if isinstance(value, bytes) else value for value in row])
                row = next(stream, None)
            self.heads[index] = row
            facts.append([table, rows])
        return digest(facts)


class _BodyBatch:
    """Track each stream only within the current transaction, including partial sends."""
    def __init__(self, connection, codec, seq):
        self.connection, self.codec, self.seq = connection, codec, seq
        self.heads, self.inserted = {}, {}
        self.arrivals, self.ranges = [], []

    def start(self, eid):
        for direction in ("request", "response"):
            self.heads[eid, direction] = (1, 0)

    def head(self, eid, direction):
        if (eid, direction) not in self.heads:
            row = self.connection.execute("""
                SELECT (SELECT COALESCE(MAX(arrival_seq),0)+1 FROM arrivals WHERE exchange_id=?1 AND direction=?2),
                       (SELECT COALESCE(MAX(body_offset+length),0) FROM body_ranges WHERE exchange_id=?1 AND direction=?2)
                FROM exchanges WHERE exchange_id=?1
                """, (eid, direction)).fetchone()
            if row is None:
                raise AppError("integrity_failed", details={"reason": "body_without_start"})
            self.heads[eid, direction] = row
        return self.heads[eid, direction]

    def append(self, eid, data, chunks):
        direction = data["direction"]
        arrival_seq, available = self.head(eid, direction)
        if available != data["offset"]:
            raise AppError("integrity_failed", details={"reason": "noncontiguous_append"})
        length = len(data["bytes"])
        descriptor = [eid, direction, arrival_seq, available, length, data["mono_ns"]]
        self.arrivals.append((*descriptor, digest(descriptor), self.seq))
        self.heads[eid, direction] = (arrival_seq+1, available+length)
        for offset, count, chunk_offset, prepared in chunks:
            if id(prepared) not in self.inserted:
                self.inserted[id(prepared)] = self.codec.insert(prepared, self.seq)
            values = [eid, direction, available+offset, count, self.inserted[id(prepared)], chunk_offset]
            self.ranges.append((*values, digest(values), self.seq))
            if len(self.ranges) == 64:
                self.flush()
        if len(self.arrivals) == 64:
            self.flush()

    def flush(self):
        # Both tables have eight columns. Keep row order for the commit digest.
        for table, rows in (("arrivals", self.arrivals), ("body_ranges", self.ranges)):
            if rows:
                values = ",".join(["(?,?,?,?,?,?,?,?)"]*len(rows))
                self.connection.execute(f"INSERT INTO {table} VALUES {values}", [v for row in rows for v in row])
                rows.clear()


class RawDay:
    def __init__(self, path: Path, *, source_id: str, day: str, capture_timezone="UTC",
                 run_id=None, producer_version="0.5.0", source_kind="local", source_host=None, readonly=False):
        self.path = Path(path)
        exists = self.path.exists()
        self.connection = connect(self.path, readonly=readonly)
        self.codec = ChunkCodec(self.connection, cache_bytes=4*1024*1024)
        self.run_id = run_id
        self.producer_version = producer_version
        try:
            if not exists and not readonly:
                self.connection.executescript(RAW_SCHEMA)
                with transaction(self.connection):
                    self.connection.execute("INSERT INTO raw_meta VALUES(1,1,?,?,?,?,?,?)",
                                            (source_id, day, capture_timezone, source_host, producer_version, source_kind))
            schema_version(self.connection)
            meta = self.connection.execute("SELECT * FROM raw_meta WHERE id=1").fetchone()
            if meta is None or meta["source_id"] != source_id or meta["day"] != day or meta["schema_version"] != 1:
                raise AppError("integrity_failed", details={"reason": "day_identity"})
            if not readonly:
                # Additive access paths; factual schema and commit hashes stay
                # unchanged. Imported/immutable readers never modify the file.
                for table in FACT_TABLES:
                    self.connection.execute(f"CREATE INDEX IF NOT EXISTS facts_commit_{table} ON {table}(commit_seq)")
                self.connection.execute("CREATE INDEX IF NOT EXISTS ranges_chunk ON body_ranges(chunk_id)")
        except BaseException:
            self.connection.close()
            raise

    def close(self):
        self.connection.close()

    @property
    def watermark(self):
        return self.connection.execute("SELECT COALESCE(MAX(commit_seq),0) FROM commits").fetchone()[0]

    def verify(self, *, blocks=True):
        integrity(self.connection)
        previous = b""
        expected = 1
        facts = FactStream(self.connection)
        for row in self.connection.execute("SELECT * FROM commits ORDER BY commit_seq"):
            if row["commit_seq"] != expected or row["previous_digest"] != previous or row["batch_digest"] != facts.digest(expected):
                raise AppError("integrity_failed", details={"reason": "commit_chain", "commit_seq": expected})
            previous = digest([row["commit_seq"], row["committed_utc_us"], previous.hex(), row["batch_digest"].hex()])
            expected += 1
        if any(row is not None for row in facts.heads):
            raise AppError("integrity_failed", details={"reason": "commit_chain", "commit_seq": expected})
        if blocks:
            for row in self.connection.execute("SELECT chunk_id FROM body_chunks ORDER BY chunk_id"):
                self.codec.decode(row[0])
        for row in self.connection.execute("SELECT * FROM body_ranges ORDER BY exchange_id,direction,body_offset"):
            values = [row[k] for k in ("exchange_id", "direction", "body_offset", "length", "chunk_id", "chunk_offset")]
            if digest(values) != row["mapping_digest"]:
                raise AppError("integrity_failed", details={"reason": "range_mapping"})
        return {"commit_seq": self.watermark, "blocks": self.connection.execute("SELECT COUNT(*) FROM body_chunks").fetchone()[0]}

    def _event(self, exchange_id, kind, payload, mono_ns, seq):
        number = self.connection.execute("SELECT COALESCE(MAX(event_seq),0)+1 FROM lifecycle_events WHERE exchange_id=?",
                                         (exchange_id,)).fetchone()[0]
        self.connection.execute("INSERT INTO lifecycle_events VALUES(?,?,?,?,?,?,?)",
                                (exchange_id, number, kind, now_us(), mono_ns, canonical(payload), seq))

    def _headers(self, exchange_id, direction, headers, seq):
        ordinal = self.connection.execute("SELECT COALESCE(MAX(ordinal),-1)+1 FROM headers WHERE exchange_id=? AND direction=?",
                                          (exchange_id, direction)).fetchone()[0]
        for index, (name, value, redacted) in enumerate(safe_headers(headers)):
            self.connection.execute("INSERT INTO headers VALUES(?,?,?,?,?,?,?)",
                                    (exchange_id, direction, ordinal+index, name, value, redacted, seq))

    def commit(self, messages):
        """Messages are private worker tuples; compression finishes before BEGIN."""
        watermark = self.watermark
        prepared_bodies = prepare_messages(self.connection, self.codec, messages, watermark)
        with transaction(self.connection):
            seq = watermark + 1
            previous = self.connection.execute("SELECT * FROM commits ORDER BY commit_seq DESC LIMIT 1").fetchone()
            previous_digest = b"" if previous is None else digest([previous["commit_seq"], previous["committed_utc_us"],
                                                                   previous["previous_digest"].hex(), previous["batch_digest"].hex()])
            self.connection.execute("INSERT INTO commits VALUES(?,?,?,?)", (seq, now_us(), previous_digest, b""))
            if self.run_id:
                starts = [data["meta"] for kind, _, data in messages if kind == "begin"]
                stamp = min((meta.started_utc_us for meta in starts), default=now_us())
                mono = min((meta.started_mono_ns for meta in starts), default=time.monotonic_ns())
                self.connection.execute("INSERT OR IGNORE INTO capture_runs VALUES(?,?,?,?,?)",
                                        (self.run_id, stamp, mono, self.producer_version, seq))
            bodies = _BodyBatch(self.connection, self.codec, seq)
            for index, (kind, handle, data) in enumerate(messages):
                eid = str(handle.key.exchange_id)
                if kind == "begin":
                    meta = data["meta"]
                    self.connection.execute("INSERT INTO exchanges VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                        eid, data["ingest_seq"], self.run_id, meta.line_id, meta.launch_id, meta.recording_session_id,
                        meta.control_session_id, meta.started_utc_us, meta.started_mono_ns, meta.method,
                        meta.request_target_safe, meta.upstream_safe, meta.client_hint, meta.provider_hint, seq
                    ))
                    bodies.start(eid)
                    self._headers(eid, "request", meta.headers, seq)
                    self._event(eid, "request_start", {}, meta.started_mono_ns, seq)
                elif kind == "body":
                    bodies.append(eid, data, prepared_bodies[index])
                elif kind == "event":
                    self._event(eid, data["kind"], data["payload"], data["mono_ns"], seq)
                    if data["headers"]:
                        self._headers(eid, "response", data["headers"], seq)
                elif kind == "finish":
                    self._finish(eid, data, seq, bodies)
                elif kind == "interrupt":
                    self._event(eid, "capture_interrupted", {"observed_end": None}, None, seq)
                elif kind == "run_end":
                    self.connection.execute("INSERT INTO capture_run_events VALUES(?,1,'normal_end',?,?,?,?)",
                                            (self.run_id, now_us(), time.monotonic_ns(), "{}", seq))
            bodies.flush()
            self.connection.execute("UPDATE commits SET batch_digest=? WHERE commit_seq=?", (fact_digest(self.connection, seq), seq))
        return seq

    def _finish(self, eid, data, seq, bodies):
        for direction in ("request", "response"):
            _, available = bodies.head(eid, direction)
            observed = data["observed"][direction]
            if data.get("abandoned") or observed > available:
                self.connection.execute("INSERT INTO gaps VALUES(?,?,1,?,?,?,?)",
                                        (eid, direction, available, observed, data.get("abandoned") or "not_saved", seq))
        self._event(eid, "exchange_end", data, data.get("mono_ns"), seq)

    def record(self, exchange_id, as_of_commit_seq=None, *, include_arrivals=False):
        seq = self.watermark if as_of_commit_seq is None else as_of_commit_seq
        row = self.connection.execute("SELECT * FROM exchanges WHERE exchange_id=? AND commit_seq<=?", (str(exchange_id), seq)).fetchone()
        if row is None:
            later = self.connection.execute("SELECT commit_seq FROM exchanges WHERE exchange_id=?", (str(exchange_id),)).fetchone()
            if later and later[0] > seq:
                raise AppError("not_found", details={"reason":"after_watermark"})
            raise AppError("not_found")
        record = dict(row)
        events = [dict(event) | {"payload": json.loads(event["payload_json"])} for event in self.connection.execute(
            "SELECT * FROM lifecycle_events WHERE exchange_id=? AND commit_seq<=? ORDER BY event_seq", (str(exchange_id), seq))]
        terminal = next((event for event in reversed(events) if event["kind"] in ("exchange_end", "capture_interrupted")), None)
        record["events"] = events
        record["headers"] = {direction: [dict(h) for h in self.connection.execute(
            "SELECT name,value_safe,redacted FROM headers WHERE exchange_id=? AND direction=? AND commit_seq<=? ORDER BY ordinal",
            (str(exchange_id), direction, seq))] for direction in ("request", "response")}
        record["body"] = {}
        legacy = self.connection.execute("SELECT limitations_json FROM legacy_records WHERE exchange_id=? AND commit_seq<=?", (str(exchange_id), seq)).fetchone()
        for direction in ("request", "response"):
            length = self.connection.execute("SELECT COALESCE(MAX(body_offset+length),0) FROM body_ranges WHERE exchange_id=? AND direction=? AND commit_seq<=?",
                                             (str(exchange_id), direction, seq)).fetchone()[0]
            gaps = [dict(gap) for gap in self.connection.execute("SELECT * FROM gaps WHERE exchange_id=? AND direction=? AND commit_seq<=? ORDER BY gap_no",
                                                                (str(exchange_id), direction, seq))]
            observed = terminal["payload"].get("observed", {}).get(direction) if terminal else length
            state = "recording"
            if terminal:
                end = terminal["payload"].get("transport_end")
                finished = end == "normal"
                if direction == "request" and end in {"cancelled", "protocol_io_error", "read_timeout"}:
                    # A response may break after the upstream accepted the
                    # entire upload. Keep response and exchange partial.
                    finished = {"request_body_end", "upstream_send_end", "response_headers"} <= {
                        event["kind"] for event in events}
                complete = terminal["kind"] == "exchange_end" and finished and not gaps and observed == length
                state = "complete" if complete else "partial"
            elif direction == "request" and any(e["kind"] == "request_body_end" for e in events):
                state = "complete"
            record["body"][direction] = {"available_end": length, "observed_end": observed,
                                           "capture_state": state, "fidelity": "exact", "gaps": gaps}
            if legacy:
                record["body"][direction].update(capture_state="partial", fidelity="reconstructed", observed_end=None)
        if legacy:
            record["started_mono_ns"] = None
            record["legacy"] = json.loads(legacy[0])
        states = {body["capture_state"] for body in record["body"].values()}
        record["capture_state"] = "partial" if "partial" in states else "recording" if "recording" in states else "complete"
        response = next((e for e in reversed(events) if e["kind"] == "response_headers"), None)
        record["status_code"] = terminal["payload"].get("status_code") if terminal else None
        if record["status_code"] is None and response:
            record["status_code"] = response["payload"].get("status_code", response["payload"].get("status"))
        record["transport_end"] = terminal["payload"].get("transport_end") if terminal else None
        record["as_of_commit_seq"] = seq
        if include_arrivals:
            record["arrivals"] = list(self.arrivals(exchange_id, as_of_commit_seq=seq))
        return record

    def arrivals(self, exchange_id, direction=None, *, as_of_commit_seq=None):
        seq = self.watermark if as_of_commit_seq is None else as_of_commit_seq
        rows = self.connection.execute("""SELECT * FROM arrivals WHERE exchange_id=? AND (? IS NULL OR direction=?)
          AND commit_seq<=? ORDER BY direction,arrival_seq""", (str(exchange_id), direction, direction, seq))
        for row in rows:
            values = [row[k] for k in ("exchange_id", "direction", "arrival_seq", "body_offset", "observed_len", "observed_mono_ns")]
            if digest(values) != row["descriptor_digest"]:
                raise AppError("integrity_failed", details={"reason": "arrival_descriptor"})
            yield {key: row[key] for key in row.keys() if key != "descriptor_digest"}

    def read(self, exchange_id, direction, start=0, end=None, as_of_commit_seq=None, *, _record=None):
        if direction not in ("request", "response") or type(start) is not int or start < 0 or (end is not None and type(end) is not int):
            raise AppError("range_invalid")
        record = _record if _record is not None else self.record(exchange_id, as_of_commit_seq)
        body = record["body"][direction]
        limit = body["observed_end"] if body["observed_end"] is not None else body["available_end"]
        end = body["available_end"] if end is None else end
        if end < start or end > limit:
            raise AppError("range_invalid", details={"observed_end": body["observed_end"]})
        seq = record["as_of_commit_seq"]
        rows = self.connection.execute("""SELECT * FROM body_ranges WHERE exchange_id=? AND direction=? AND commit_seq<=?
          AND body_offset<? AND body_offset+length>? ORDER BY body_offset""", (str(exchange_id), direction, seq, end, start)).fetchall()
        output = bytearray()
        position = start
        for row in rows:
            values = [row[k] for k in ("exchange_id", "direction", "body_offset", "length", "chunk_id", "chunk_offset")]
            if digest(values) != row["mapping_digest"]:
                raise AppError("integrity_failed", details={"reason": "range_mapping"})
            if row["body_offset"] > position:
                break
            raw = self.codec.decode(row["chunk_id"])
            left = max(position, row["body_offset"])
            right = min(end, row["body_offset"]+row["length"])
            offset = row["chunk_offset"]+left-row["body_offset"]
            if row["chunk_offset"]+row["length"] > len(raw):
                raise AppError("integrity_failed", details={"reason": "chunk_range"})
            output.extend(raw[offset:offset+right-left])
            position = right
        if position != end:
            raise AppError("raw_range_missing", details={"available_ranges": [[0, body["available_end"]]], "observed_end": body["observed_end"]})
        return RawRead(start, end, body["available_end"], body["observed_end"], body["fidelity"], body["capture_state"], bytes(output), "verified", seq)

    def recover(self, source_id):
        from ccwa.core.ids import ExchangeKey
        from ccwa.store.types import CaptureHandle
        ids = self.connection.execute("""SELECT exchange_id FROM exchanges e WHERE NOT EXISTS
          (SELECT 1 FROM lifecycle_events l WHERE l.exchange_id=e.exchange_id AND l.kind IN ('exchange_end','capture_interrupted'))
          ORDER BY origin_ingest_seq""").fetchall()
        if ids:
            self.commit([("interrupt", CaptureHandle(ExchangeKey(source_id, row[0]), ""), {}) for row in ids])
        return len(ids)

    def changed_exchange_ids(self, after, through):
        """Changed owners of append-only facts, including earlier unfinished uploads.

        New chunks are visible through body_ranges. Run-level facts cannot
        change a step on their own. Recovery writes lifecycle_events or gaps.
        """
        tables = ("exchanges", "headers", "lifecycle_events", "body_ranges", "arrivals", "gaps", "legacy_records")
        query = " UNION ".join(f"SELECT exchange_id FROM {table} WHERE commit_seq>:low AND commit_seq<=:high"
                               for table in tables)
        for row in self.connection.execute(query, {"low": after, "high": through}):
            yield row[0]

    def exchange_changes(self, after, through):
        """Normal run-end facts do not change any exchange projection."""
        for table in FACT_TABLES:
            extra = " AND kind!='normal_end'" if table == "capture_run_events" else ""
            if self.connection.execute(f"SELECT 1 FROM {table} WHERE commit_seq>? AND commit_seq<=?{extra} LIMIT 1",
                                       (after, through)).fetchone():
                return True
        return False

    def end_run(self):
        if not self.run_id or self.connection.execute("SELECT 1 FROM capture_run_events WHERE run_id=? AND kind='normal_end'", (self.run_id,)).fetchone():
            return
        row = self.connection.execute("SELECT exchange_id FROM exchanges WHERE run_id=? LIMIT 1", (self.run_id,)).fetchone()
        if row:
            from ccwa.core.ids import ExchangeKey
            from ccwa.store.types import CaptureHandle
            source = self.connection.execute("SELECT source_id FROM raw_meta").fetchone()[0]
            self.commit([("run_end", CaptureHandle(ExchangeKey(source, row[0]), ""), {})])
