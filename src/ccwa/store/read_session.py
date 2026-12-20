# feature_ids: REC-04, PRO-05, SEQ-01, NFR-04
"""Explicit bounded fact-read scope for replay and frozen query batches.

RawDay still owns validation, decoding and watermark projection. This scope
reuses its readonly handles and the recorder's existing maintenance leases.
It performs no writes and must not outlive its caller's batch or generator.
"""
from collections import OrderedDict

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef, ExchangeKey, decode_step_id, encode_step_id
from ccwa.store.query_io import checkpoint_connection
from ccwa.store.raw import RawDay


class FactReadSession:
    def __init__(self, raw, maximum=8):
        self.raw, self.maximum = raw, maximum
        self.catalog = None
        self.days = OrderedDict()

    def __enter__(self):
        self._catalog_reader = checkpoint_connection(self.raw.catalog.path, readonly=True)
        self.catalog = self._catalog_reader.__enter__()
        return self

    def __exit__(self, *error):
        try:
            for day in self.days.values():
                self.raw._close_read(day)
            self.days.clear()
        finally:
            self.catalog = None
            self._catalog_reader.__exit__(*error)

    def _location(self, key):
        row = self.catalog.execute("SELECT day,ingest_seq FROM exchange_locations WHERE source_id=? AND exchange_id=?",
            (str(key.source_id), str(key.exchange_id))).fetchone()
        if row is None:
            raise AppError("not_found")
        return DayRef(key.source_id, row["day"]), row["ingest_seq"]

    def pin_day(self, ref):
        """Hold a read lease until this session ends or evicts its handle."""
        self._day(ref)

    def _day(self, ref):
        if ref in self.days:
            self.days.move_to_end(ref)
            return self.days[ref]
        if len(self.days) == self.maximum:
            _, old = self.days.popitem(last=False)
            self.raw._close_read(old)
        lease = (str(ref.source_id), ref.day.isoformat())
        with self.raw._condition:
            if lease in self.raw._blocked_days:
                raise AppError("day_busy")
            self.raw._read_leases[lease] = self.raw._read_leases.get(lease, 0)+1
        try:
            day = RawDay(self.raw.catalog.path_for(ref), source_id=str(ref.source_id), day=ref.day.isoformat(), readonly=True)
            day._lease_ref = lease
            self.days[ref] = day
            return day
        except BaseException:
            with self.raw._condition:
                self.raw._read_leases[lease] -= 1
            raise

    def get_exchange(self, step_id, *, as_of_commit_seq=None, include_arrivals=False):
        key = decode_step_id(step_id) if isinstance(step_id, str) else step_id
        ref, ingest = self._location(key)
        return self._record(key, ref, ingest, as_of_commit_seq, include_arrivals)

    def watermark(self, day):
        return self._day(day).watermark

    def exchange_changes(self, day, after, through):
        return self._day(day).exchange_changes(after, through)

    def replay_catalog_ready(self, context):
        """Do not certify a raw watermark that hides an unconfirmed exchange.

        The writer commits raw facts before confirming their receipt. Ordinary
        frozen queries may omit that row; a replay claiming the entire watermark
        cannot, or confirmation alone would never schedule the missing row.
        """
        for item in context['commit_seq']:
            ref = DayRef(item['source_id'], item['day'])
            candidates = self.catalog.execute("""SELECT exchange_id,state FROM ingest_receipts
              WHERE source_id=? AND day=? AND (state='pending' OR
                (state='ready' AND ready_catalog_revision>?))""",
                (item['source_id'], item['day'], context['catalog_revision']))
            for row in candidates:
                try:
                    self._day(ref).record(row['exchange_id'], item['commit_seq'])
                except AppError as error:
                    if error.code == 'not_found' and (row['state'] == 'pending' or
                            error.details.get('reason') == 'after_watermark'):
                        # A reservation without facts, or facts newer than this
                        # vector, does not block complete replay of this vector.
                        continue
                    raise
                return False
        return True

    def _record(self, key, ref, ingest, watermark, arrivals=False):
        return self._day(ref).record(key.exchange_id, watermark, include_arrivals=arrivals) | {
            "step_id": encode_step_id(key), "source_id": str(key.source_id), "day": ref.day.isoformat(), "ingest_seq": ingest}

    def replay_batches(self, context, day, after, *, limit=32):
        """Use the published day watermark only after replay_catalog_ready."""
        if after is None:
            before = None
            while batch := self.list_records_at(context, limit=limit, before_ingest_seq=before):
                yield batch
                before = batch[-1]["ingest_seq"]
            return
        from itertools import batched
        through = context["commit_seq"][0]["commit_seq"]
        for ids in batched(self._day(day).changed_exchange_ids(after, through), limit):
            rows = []
            for eid in ids:
                location = self.catalog.execute("""SELECT r.ingest_seq FROM exchange_locations e
                    JOIN ingest_receipts r ON e.ingest_seq=r.ingest_seq
                    WHERE e.source_id=? AND e.exchange_id=? AND e.day=?
                    AND r.state='ready' AND r.ready_catalog_revision<=?""",
                    (str(day.source_id), eid, day.day.isoformat(), context["catalog_revision"])).fetchone()
                if not location:
                    raise AppError("revision_conflict", details={"reason": "unconfirmed_exchange"})
                rows.append(self._record(ExchangeKey(day.source_id, eid), day, location[0], through))
            yield rows

    def list_records_at(self, context, *, limit=100, before_ingest_seq=None):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise AppError("bad_parameter", details={"field": "limit"})
        watermarks = {(item["source_id"], item["day"]): item["commit_seq"] for item in context["commit_seq"]}
        result = []
        while len(result) < limit:
            candidates = self.raw.catalog.list_locations(connection=self.catalog, limit=limit-len(result),
                before_ingest_seq=before_ingest_seq,
                catalog_revision=context["catalog_revision"], resolved_days=context["resolved_days"],
                client_session_id=context.get("member_predicate", {}).get("client_session_id"),
                thread_id=context.get("member_predicate", {}).get("thread_id"),
                include_descendants=context.get("member_predicate", {}).get("include_descendants", False),
                membership_revision=context.get("membership_catalog_revision"))
            if not candidates:
                break
            for item in candidates:
                location = (item["source_id"], item["day"])
                if location not in watermarks:
                    raise AppError("bad_parameter", details={"reason": "missing_snapshot_watermark"})
                try:
                    row = self._record(ExchangeKey(item["source_id"], item["exchange_id"]),
                        DayRef(*location), item["ingest_seq"], watermarks[location])
                except AppError as error:
                    if error.code != "not_found" or error.details.get("reason") != "after_watermark":
                        raise
                    # A later catalog observation can include commits newer than
                    # the frozen raw vector. Skip only proven future records.
                    continue
                result.append(row)
                if len(result) == limit:
                    return result
            before_ingest_seq = candidates[-1]["ingest_seq"]
        return result

    def iter_wire(self, step_id, direction, as_of_commit_seq=None, *, _record=None):
        key = decode_step_id(step_id) if isinstance(step_id, str) else step_id
        ref, _ = self._location(key)
        day = self._day(ref)
        seq = day.watermark if as_of_commit_seq is None else as_of_commit_seq
        if _record and _record.get("step_id") == encode_step_id(key) and _record.get("as_of_commit_seq") == seq:
            record = _record
        else:
            record = day.record(key.exchange_id, seq)
        if record["body"][direction]["fidelity"] == "reconstructed":
            length = record["body"][direction]["available_end"]
            for start in range(0, length, 65536):
                yield {"bytes": day.read(key.exchange_id, direction, start, min(start+65536, length), seq, _record=record).bytes,
                    "raw_offset": start, "arrival_seq": None}
            return
        for arrival in day.arrivals(key.exchange_id, direction, as_of_commit_seq=seq):
            origin = arrival["body_offset"]
            for offset in range(0, arrival["observed_len"], 65536):
                start, end = origin+offset, origin+min(offset+65536, arrival["observed_len"])
                yield {"bytes": day.read(key.exchange_id, direction, start, end, seq, _record=record).bytes,
                    "raw_offset": start, "arrival_seq": arrival["arrival_seq"], "observed_mono_ns": arrival["observed_mono_ns"]}


def read_records(raw, context, *, limit=100, before_ingest_seq=None, facts=None):
    if facts is not None:
        return facts.list_records_at(context, limit=limit, before_ingest_seq=before_ingest_seq)
    with FactReadSession(raw) as session:
        return session.list_records_at(context, limit=limit, before_ingest_seq=before_ingest_seq)
