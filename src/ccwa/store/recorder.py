# feature_ids: REC-01, REC-02, REC-04, REC-09, NFR-04
"""One bounded writer. The forwarding path never performs SQL or compression."""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import threading
import time
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef, ExchangeKey, decode_step_id, encode_step_id
from ccwa.store.catalog import Catalog
from ccwa.store.db import canonical, now_us
from ccwa.store.raw import RawDay
from ccwa.store.types import CaptureHandle, ExchangeStart, RecorderLimits, safe_headers
from ccwa.store.capture_recovery import CaptureRecovery, failure_reason


class CaptureStore:
    def __init__(self, root: Path, *, capture_timezone="UTC", source_id=None,
                 limits=None, fault_hook=None, clock_us=None, source_host=None):
        self.root = Path(root)
        self.capture_timezone = capture_timezone
        self.source_id = source_id
        self.source_host = source_host
        self.limits = limits or RecorderLimits()
        self.fault_hook = fault_hook
        self.clock_us = clock_us or now_us
        self.catalog = Catalog(self.root)
        self.catalog_revision = 0
        self._condition = threading.Condition()
        self._queue = deque()
        self._active = {}
        self._queued_bytes = self._queued_segments = self._control_bytes = self._control_events = 0
        self._failed_count = self._dropped_count = 0
        self._last_error = None
        self._running = self._stopping = False
        self._processing = False
        self._flush_requested = False
        self._thread = None
        self._days = {}
        self._blocked_days = set()
        self._read_leases = {}
        self._recovery = CaptureRecovery(self.limits.active_exchanges, self.limits.control_bytes)

    def start(self):
        if self._running:
            return self
        from zoneinfo import ZoneInfo
        import socket
        self.source_host = self.source_host if self.source_host is not None else socket.gethostname()
        self._timezone = None if self.capture_timezone == "local" else timezone.utc if self.capture_timezone == "UTC" else ZoneInfo(self.capture_timezone)
        self.source_id = self.catalog.start(self.source_id)
        from ccwa.store.bundle import BundleManager
        from ccwa.store.artifacts import ArtifactStore
        BundleManager(self, ArtifactStore(self.root).start()).recover()
        self.catalog.recover_pending()
        # Only local fact files are writable; imported evidence is never repaired.
        for item in self.catalog.days():
            if item["storage_class"] != "local" or item["state"] != "ready":
                continue
            path = self.catalog.path_for(DayRef(item["source_id"], item["day"]))
            if not path.exists():
                continue
            day = RawDay(path, source_id=item["source_id"], day=item["day"])
            try:
                day.verify()
                day.recover(item["source_id"])
            finally:
                day.close()
        self.catalog_revision = self.catalog.revision
        self._run_id = str(uuid4())
        self._stopping = False
        self._running = True
        self._thread = threading.Thread(target=self._worker, name="ccwa-fact-writer", daemon=True)
        self._thread.start()
        return self

    def _fault(self, stage, value=None):
        if self.fault_hook:
            self.fault_hook(stage, value)

    def _failure(self, error):
        self._failed_count += 1
        self._last_error = failure_reason(error)

    def _enqueue_control(self, kind, handle, data):
        # Every accepted handle reserves its final summary independently of events.
        if kind == "begin":
            meta = data["meta"]
            size = len(canonical(meta.headers).encode("utf-8")) + sum(len(str(value).encode("utf-8")) for value in vars(meta).values() if not isinstance(value, tuple)) + 1024
        else:
            size = len(canonical(data).encode("utf-8"))
        if kind != "finish" and (self._control_events >= self.limits.control_events-self.limits.active_exchanges
                                  or self._control_bytes + size > self.limits.control_bytes//2):
            handle.abandoned = handle.abandoned or "control_queue_full"
            self._dropped_count += 1
            return False
        self._control_events += 1
        self._control_bytes += size
        self._queue.append((kind, handle, data, size))
        self._condition.notify()
        return True

    def begin(self, meta):
        try:
            value = ExchangeStart.from_value(meta)
            value = replace(value, exchange_id=value.exchange_id or uuid4(),
                            started_utc_us=value.started_utc_us if value.started_utc_us is not None else self.clock_us(),
                            started_mono_ns=value.started_mono_ns if value.started_mono_ns is not None else time.monotonic_ns(),
                            headers=tuple(safe_headers(value.headers)))
            if len(canonical(value.headers).encode("utf-8")) > 65536:
                raise AppError("input_too_large")
            day = datetime.fromtimestamp(value.started_utc_us/1_000_000, self._timezone).date().isoformat()
            handle = CaptureHandle(ExchangeKey(self.source_id, value.exchange_id), day)
            with self._condition:
                if (not self._running or self._stopping or len(self._active) >= self.limits.active_exchanges
                        or (self.source_id, day) in self._blocked_days):
                    self._dropped_count += 1
                    return None
                if str(handle.key.exchange_id) in self._active:
                    raise AppError("bad_parameter", details={"reason": "duplicate_exchange"})
                if not self._enqueue_control("begin", handle, {"meta": value}):
                    return None
                self._active[str(handle.key.exchange_id)] = handle
            return handle
        except Exception as error:
            with self._condition:
                self._failure(error)
            return None

    def append(self, handle, direction, data, mono_ns=None):
        if handle is None:
            return False
        try:
            if direction not in ("request", "response") or not isinstance(data, bytes):
                raise AppError("bad_parameter")
            with self._condition:
                if handle.finished or not self._running:
                    return False
                offset = handle.seen[direction]
                handle.seen[direction] += len(data)
                if not data:
                    return True
                segments = (len(data)+65535)//65536
                limit = self.limits
                fits = (self._queued_bytes+len(data) <= limit.total_bytes and handle.queued_bytes+len(data) <= limit.exchange_bytes
                        and self._queued_segments+segments <= limit.total_segments
                        and handle.queued_segments+segments <= limit.exchange_segments)
                if handle.abandoned or handle.failed or not fits:
                    handle.abandoned = handle.abandoned or "body_queue_full"
                    self._dropped_count += 1
                    return False
                self._queued_bytes += len(data)
                self._queued_segments += segments
                handle.queued_bytes += len(data)
                handle.queued_segments += segments
                self._queue.append(("body", handle, {"direction": direction, "bytes": data, "offset": offset,
                                                       "mono_ns": mono_ns if mono_ns is not None else time.monotonic_ns()}, segments))
                self._condition.notify()
                return True
        except Exception as error:
            with self._condition:
                self._failure(error)
                handle.abandoned = "invalid_capture_message"
            return False

    offer = append

    def event(self, handle, kind, payload=None, *, headers=(), mono_ns=None):
        if handle is None:
            return False
        try:
            if kind not in ("request_body_end", "upstream_send_end", "response_headers", "response_first_byte", "response_last_byte", "capture_abandoned"):
                raise AppError("bad_parameter")
            data = {"kind": kind, "payload": payload or {}, "headers": safe_headers(headers),
                    "mono_ns": mono_ns if mono_ns is not None else time.monotonic_ns()}
            with self._condition:
                if handle.finished or not self._running:
                    return False
                return self._enqueue_control("event", handle, data)
        except Exception as error:
            with self._condition:
                self._failure(error)
                handle.abandoned = "invalid_capture_message"
            return False

    def finish(self, handle, terminal=None, *, transport_end="normal", status_code=None):
        if handle is None:
            return
        try:
            terminal = terminal or {}
            with self._condition:
                if handle.finished:
                    return
                handle.finished = True
                observed = {direction: max(handle.seen[direction], terminal.get(direction+"_seen", handle.seen[direction])) for direction in ("request", "response")}
                end = terminal.get("transport_end", transport_end)
                if end not in ("normal", "cancelled", "connect_error", "read_timeout", "write_timeout", "protocol_io_error"):
                    end = "protocol_io_error"
                allowed_timing = ("request_started_ns", "request_finished_ns", "upstream_send_end_ns", "response_headers_ns",
                                  "response_first_byte_ns", "response_finished_ns", "exchange_end_ns")
                timing = {key: value for key, value in terminal.get("timing", {}).items() if key in allowed_timing and type(value) is int and value >= 0}
                reason = terminal.get("reason")
                data = {"transport_end": end, "status_code": terminal.get("status_code", status_code),
                        "observed": observed, "abandoned": handle.abandoned, "reason": str(reason)[:512] if reason else None,
                        "timing": timing, "mono_ns": time.monotonic_ns()}
                self._enqueue_control("finish", handle, data)
        except Exception as error:
            with self._condition:
                self._failure(error)

    def health(self):
        with self._condition:
            return {"active": len(self._active), "queue_bytes": self._queued_bytes, "queue_segments": self._queued_segments,
                    "failed_count": self._failed_count, "dropped_count": self._dropped_count,
                    "degraded": bool(self._last_error or any(h.abandoned for h in self._active.values())),
                    "pending_recovery": len(self._recovery.pending), "recovery_dropped_count": self._recovery.dropped,
                    "last_error": self._last_error, "catalog_revision": self.catalog_revision}

    def flush(self, timeout=5):
        deadline = time.monotonic()+timeout
        with self._condition:
            self._flush_requested = True
            self._condition.notify_all()
            while self._queue or self._processing:
                remaining = deadline-time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
        return True

    def close(self, timeout=10):
        with self._condition:
            self._stopping = True
            for handle in tuple(self._active.values()):
                self.finish(handle, transport_end="cancelled")
            self._condition.notify_all()
        if self._thread:
            self._thread.join(timeout)
            if self._thread.is_alive():
                raise AppError("storage_unavailable", details={"reason": "writer_shutdown_timeout"})

    def _worker(self):
        try:
            while True:
                self._recover_failures()
                with self._condition:
                    if not self._queue and not self._stopping:
                        self._condition.wait(self.limits.flush_seconds)
                    if not self._queue and self._stopping:
                        break
                    if not self._queue:
                        continue
                    deadline = time.monotonic()+self.limits.flush_seconds
                    while (not self._flush_requested and not self._stopping and self._queued_bytes < self.limits.batch_bytes
                           and not any(message[0] in ("finish", "close_day") for message in self._queue)):
                        remaining = deadline-time.monotonic()
                        if remaining <= 0:
                            break
                        self._condition.wait(remaining)
                    self._flush_requested = False
                    batch = []
                    size = 0
                    while self._queue and size < self.limits.batch_bytes:
                        message = self._queue.popleft()
                        batch.append(message)
                        size += len(message[2]["bytes"]) if message[0] == "body" else message[3]
                    self._processing = True
                groups = {}
                closures = []
                for message in batch:
                    if message[0] == "close_day":
                        closures.append(message[2])
                        continue
                    groups.setdefault(message[1].day, []).append(message)
                for day, messages in groups.items():
                    self._write_day(day, messages)
                while len(self._days) > 4:
                    oldest = next(iter(self._days))
                    self._days.pop(oldest).close()
                for refs, done in closures:
                    for source, day in refs:
                        if source == self.source_id and day in self._days:
                            self._days.pop(day).close()
                    done.set()
                with self._condition:
                    for kind, handle, data, budget in batch:
                        if kind == "close_day":
                            continue
                        if kind == "body":
                            self._queued_bytes -= len(data["bytes"])
                            self._queued_segments -= budget
                            handle.queued_bytes -= len(data["bytes"])
                            handle.queued_segments -= budget
                        else:
                            self._control_events -= 1
                            self._control_bytes -= budget
                        if kind == "finish":
                            self._active.pop(str(handle.key.exchange_id), None)
                    self._processing = False
                    self._condition.notify_all()
        finally:
            for day in self._days.values():
                try:
                    day.end_run()
                except Exception as error:
                    with self._condition:
                        self._failure(error)
                day.close()
            self._days.clear()
            with self._condition:
                self._running = False
                self._condition.notify_all()

    def _write_day(self, day, messages):
        try:
            usable = []
            for kind, handle, data, _ in messages:
                if handle.failed:
                    self._recovery.remember([(kind, handle, data, 0)], handle.abandoned)
                    continue
                if kind == "begin":
                    data["ingest_seq"] = self.catalog.reserve(handle.key, day)
                    self._fault("after_reserve", handle)
                usable.append((kind, handle, data))
            if not usable:
                return
            raw = self._open_day(day)
            self._fault("before_raw_commit", usable)
            raw.commit(usable)
            self._fault("after_raw_commit", usable)
            for kind, handle, _ in usable:
                if kind == "begin":
                    self.catalog.confirm(handle.key)
            self.catalog_revision = self.catalog.revision
            if not self._recovery.pending:
                self._last_error = None
        except Exception as error:
            with self._condition:
                self._failure(error)
                for _, handle, _, _ in messages:
                    handle.failed = True
                    handle.abandoned = self._last_error
                self._recovery.remember(messages, self._last_error)

    def _open_day(self, day):
        if day not in self._days:
            zone = self.capture_timezone
            if zone == "local":
                zone += datetime.fromisoformat(day+"T12:00:00").astimezone().strftime("%z")
            self._days[day] = RawDay(self.root/"local"/day/"raw.sqlite", source_id=self.source_id, day=day,
                capture_timezone=zone, run_id=self._run_id, source_host=self.source_host)
        return self._days[day]

    def _recover_failures(self):
        if not self._recovery.pending:
            return
        try:
            self._recovery.retry(self.catalog, self._open_day, self._fault)
            with self._condition:
                self.catalog_revision = self.catalog.revision
                if not self._recovery.pending:
                    self._last_error = None
        except Exception as error:
            with self._condition:
                self._failure(error)

    def _open_read(self, key):
        ref, _ = self.catalog.locate(key)
        lease = (str(ref.source_id), ref.day.isoformat())
        with self._condition:
            if lease in self._blocked_days:
                raise AppError("day_busy")
            self._read_leases[lease] = self._read_leases.get(lease, 0)+1
        try:
            raw = RawDay(self.catalog.path_for(ref), source_id=str(ref.source_id), day=ref.day.isoformat(), readonly=True)
            raw._lease_ref = lease
            return raw
        except BaseException:
            with self._condition:
                self._read_leases[lease] -= 1
            raise

    def _close_read(self, raw):
        raw.close()
        with self._condition:
            self._read_leases[raw._lease_ref] -= 1

    @contextmanager
    def maintenance_guard(self, refs):
        keys = {(str(ref.source_id), ref.day.isoformat()) for ref in refs}
        with self._condition:
            if keys & self._blocked_days or any(self._read_leases.get(key, 0) for key in keys):
                raise AppError("day_busy")
            if any((str(handle.key.source_id), handle.day) in keys for handle in self._active.values()):
                raise AppError("recording_active")
            self._blocked_days.update(keys)
            done = threading.Event()
            if self._running:
                self._queue.append(("close_day", None, (keys, done), 0))
                self._condition.notify()
            else:
                done.set()
        try:
            if not done.wait(5):
                raise AppError("day_busy")
            yield
        finally:
            with self._condition:
                self._blocked_days.difference_update(keys)

    def read_raw(self, step_id, direction, start=0, end=None, as_of_commit_seq=None, *, snapshot_context=None):
        key = decode_step_id(step_id) if isinstance(step_id, str) else step_id
        if snapshot_context is not None:
            as_of_commit_seq = self.catalog.visible_watermark(key, snapshot_context)
        day = self._open_read(key)
        try:
            return day.read(key.exchange_id, direction, start, end, as_of_commit_seq)
        finally:
            self._close_read(day)

    def get_exchange(self, step_id, *, as_of_commit_seq=None, include_arrivals=False):
        key = decode_step_id(step_id) if isinstance(step_id, str) else step_id
        ref, ingest_seq = self.catalog.locate(key)
        day = self._open_read(key)
        try:
            return day.record(key.exchange_id, as_of_commit_seq, include_arrivals=include_arrivals) | {"step_id": encode_step_id(key), "source_id": str(key.source_id),
                                                                  "day": ref.day.isoformat(), "ingest_seq": ingest_seq}
        finally:
            self._close_read(day)

    def list_exchanges(self, *, limit=100, before_ingest_seq=None, catalog_revision=None):
        return [self.get_exchange(ExchangeKey(item["source_id"], item["exchange_id"]))
                for item in self.catalog.list_locations(limit=limit, before_ingest_seq=before_ingest_seq, catalog_revision=catalog_revision)]

    def iter_wire(self, step_id, direction, as_of_commit_seq=None):
        key = decode_step_id(step_id) if isinstance(step_id, str) else step_id
        day = self._open_read(key)
        try:
            seq = day.watermark if as_of_commit_seq is None else as_of_commit_seq
            record = day.record(key.exchange_id, seq)
            for arrival in day.arrivals(key.exchange_id, direction, as_of_commit_seq=seq):
                origin = arrival["body_offset"]
                for offset in range(0, arrival["observed_len"], 65536):
                    start, end = origin+offset, origin+min(offset+65536, arrival["observed_len"])
                    yield {"bytes": day.read(key.exchange_id, direction, start, end, seq, _record=record).bytes,
                           "raw_offset": start, "arrival_seq": arrival["arrival_seq"], "observed_mono_ns": arrival["observed_mono_ns"]}
        finally:
            self._close_read(day)

    def get_days(self):
        return self.catalog.days()

    def list_records_at(self, context, *, limit=100, before_ingest_seq=None):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise AppError("bad_parameter", details={"field": "limit"})
        watermarks = {(item["source_id"], item["day"]): item["commit_seq"] for item in context["commit_seq"]}
        records = []
        for item in self.catalog.list_locations(limit=limit, before_ingest_seq=before_ingest_seq,
                                                catalog_revision=context["catalog_revision"], resolved_days=context["resolved_days"]):
            key = (item["source_id"], item["day"])
            if key not in watermarks:
                raise AppError("bad_parameter", details={"reason": "missing_snapshot_watermark"})
            records.append(self.get_exchange(ExchangeKey(item["source_id"], item["exchange_id"]), as_of_commit_seq=watermarks[key]))
        return records

    def project_at(self, step_id, context):
        key = decode_step_id(step_id) if isinstance(step_id, str) else step_id
        seq = self.catalog.visible_watermark(key, context)
        return self.get_exchange(key, as_of_commit_seq=seq)

    def get_sources(self):
        from ccwa.store.db import opened
        with opened(self.catalog.path, readonly=True) as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM sources ORDER BY source_id")]

    def get_watermarks(self, days=None):
        from ccwa.store.db import opened
        references = days if days is not None else [DayRef(item["source_id"], item["day"]) for item in self.catalog.days() if item["state"] == "ready"]
        values = []
        for ref in references:
            with opened(self.catalog.path_for(ref), readonly=True) as connection:
                seq = connection.execute("SELECT COALESCE(MAX(commit_seq),0) FROM commits").fetchone()[0]
            values.append(ref.to_dict() | {"commit_seq": seq})
        return values
