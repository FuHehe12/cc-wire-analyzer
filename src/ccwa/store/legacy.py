# feature_ids: REC-03, REC-07, NFR-07
"""Offline 0.4 conversion: copy, full verification, then publish a new bundle."""
from datetime import datetime
import hashlib
import os
from pathlib import Path
import tempfile
from uuid import uuid5, NAMESPACE_URL
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import DayRef, ExchangeKey
from ccwa.store.bundle import BundleManager
from ccwa.store.catalog import Catalog
from ccwa.store.db import canonical
from ccwa.store.legacy_input import records, fingerprint, MAX_RECORD
from ccwa.store.legacy_write import append, verify_record
from ccwa.store.raw import RawDay


def location(record, zone):
    value = record.get("ts_start")
    try:
        if not isinstance(value, str):
            raise ValueError
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=zone)
            # Ambiguous or nonexistent local times need an explicit offset in
            # the source record; silently guessing would alter ordering.
            if parsed.utcoffset() != parsed.replace(fold=1).utcoffset():
                raise ValueError
        stamp = int(parsed.timestamp()*1_000_000)
        day = value[:10]
        return day, stamp
    except (ValueError, OverflowError):
        raise bad_parameter("ts_start", "legacy_explicit_valid_timestamp_required") from None


def convert(inputs, output, *, timezone):
    if any(Path(value).is_symlink() for value in inputs) or Path(output).is_symlink():
        raise bad_parameter("inputs", "symlink_not_allowed")
    paths = [Path(value).resolve() for value in inputs]
    target = Path(output).resolve()
    if not paths or len(paths) > 10000 or len(set(paths)) != len(paths) or target.suffix != ".ccwa" or target.exists():
        raise bad_parameter("output", "new_ccwa_file_and_unique_inputs_required")
    report_path = target.with_suffix(".conversion.json")
    if report_path.exists() or any(target == path or target.is_relative_to(path) for path in paths):
        raise bad_parameter("output", "must_not_overlap_input")
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise bad_parameter("timezone", "invalid_timezone") from None
    before = [fingerprint(path) for path in paths]
    source = str(uuid5(NAMESPACE_URL, "ccwa-legacy:"+hashlib.sha256(canonical(before).encode()).hexdigest()))
    report = {"schema_version": 1, "source_id": source, "source_timezone": timezone, "inputs": before,
        "records": 0, "logical_fields_verified": False, "input_files_unchanged": False,
        "original_http_bytes": "not_recorded_by_0.4", "fidelity": "reconstructed"}
    with tempfile.TemporaryDirectory(prefix="ccwa-legacy-convert-") as directory:
        root = Path(directory)
        catalog = Catalog(root)
        catalog.start(source)
        days = {}
        try:
            for input_no, (path, signature) in enumerate(zip(paths, before)):
                with records(path) as reader:
                    for number, record in enumerate(reader):
                        if len(canonical(record).encode()) > MAX_RECORD:
                            raise AppError("input_too_large")
                        day_name, stamp = location(record, zone)
                        key = ExchangeKey(source, uuid5(NAMESPACE_URL, f"{source}:{input_no}:{number}"))
                        ingest = catalog.reserve(key, day_name)
                        ref = DayRef(source, day_name)
                        if day_name not in days:
                            path_to_day = catalog.path_for(ref)
                            path_to_day.parent.mkdir(parents=True, exist_ok=True)
                            days[day_name] = RawDay(path_to_day, source_id=source, day=day_name, capture_timezone=timezone, source_kind="legacy")
                        day = days[day_name]
                        bodies = append(day, key, ingest, record, stamp, signature["sha256"], number, timezone)
                        verify_record(day, key, record, signature["sha256"], number)
                        for direction, content in bodies.items():
                            actual = b"".join(day.read(key.exchange_id, direction, at, min(at+1024*1024, len(content))).bytes
                                for at in range(0, len(content), 1024*1024))
                            if actual != content:
                                raise AppError("integrity_failed", details={"reason": "legacy_body_roundtrip"})
                        catalog.confirm(key)
                        report["records"] += 1
            if not report["records"]:
                raise bad_parameter("inputs", "no_legacy_records")
            if before != [fingerprint(path) for path in paths]:
                raise AppError("integrity_failed", details={"reason": "legacy_source_changed"})
            for day in days.values():
                day.verify()
        finally:
            for day in days.values():
                day.close()
        # The temporary home is never the user's service home; its writer starts
        # only after every legacy day has passed a full byte and commit audit.
        from ccwa.store.recorder import CaptureStore
        raw = CaptureStore(root).start()
        try:
            BundleManager(raw).export([DayRef(source, name) for name in sorted(days)], target)
        finally:
            raw.close()
    report.update(logical_fields_verified=True, input_files_unchanged=True)
    # Exclusive creation also protects a file created while conversion ran.
    with report_path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(canonical(report))
        stream.flush()
        os.fsync(stream.fileno())
    return report | {"output": str(target), "report": str(report_path)}
