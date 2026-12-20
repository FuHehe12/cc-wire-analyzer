# feature_ids: PRO-01, PRO-02, PRO-05, REC-04, REC-06, NFR-04
"""Two bounded replay workers; raw capture never waits for derived work."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import hashlib
import threading
import json
import time

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef, decode_step_id
from ccwa.protocol.dialects import DIALECT_VERSION
from ccwa.protocol.known import KNOWN_SET_VERSION
from ccwa.protocol.service import parse_exchange
from ccwa.protocol.types import ExchangeInput, WireChunk, PARSER_VERSION, to_dict
from ccwa.query.cursors import canonical
from ccwa.analysis.search import SEARCH_VERSION
from ccwa.store.search import SearchIndex
from ccwa.store.read_session import FactReadSession
from ccwa.query.projections import search_occurrences
from ccwa.query.timeline_workers import TimelinePublisher
from ccwa.timeline.types import RULE_VERSION


VERSIONS = {"schema": 1, "parser": PARSER_VERSION, "dialect": DIALECT_VERSION,
            "known_set": KNOWN_SET_VERSION, "search": SEARCH_VERSION,
            "replay": "catalog-visible-1"}


class ContentSink:
    def __init__(self, batch):
        self.batch = batch

    def put(self, ref, chunks):
        self.batch.put(to_dict(ref), chunks)


class ReplayWorkers:
    def __init__(self, raw, derived, changed, *, jobs=None, cache_days=lambda: 7):
        self.raw, self.derived, self.changed = raw, derived, changed
        self.search = SearchIndex(derived)
        self.stop = threading.Event()
        self.local = threading.local()
        self.publication_lock = threading.Lock()
        self.executor = None
        self.task = None
        self.completed = {}
        self.health = {"active": 0, "pending_days": 0, "failed_count": 0, "last_error": None}
        self.timeline = TimelinePublisher(raw, derived, checkpoint=lambda: not self.stop.is_set())
        from ccwa.query.cache_jobs import CacheJobs
        self.cache_jobs = CacheJobs(self, jobs, cache_days=cache_days)

    async def start(self):
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ccwa-replay")
        self.task = asyncio.create_task(self._run())

    async def close(self):
        self.stop.set()
        if self.task:
            await self.task
            self.task = None
        if self.executor:
            await asyncio.to_thread(self.executor.shutdown, wait=True, cancel_futures=True)
            self.executor = None

    async def _run(self):
        loop = asyncio.get_running_loop()
        while not self.stop.is_set():
            acquired = self.publication_lock.acquire(blocking=False)
            try:
                if acquired:
                    await self._cycle(loop)
            except Exception as error:
                self.health["failed_count"] += 1
                self.health["last_error"] = error.code if isinstance(error, AppError) else "internal"
                self.changed()
            finally:
                if acquired:
                    self.publication_lock.release()
            for _ in range(10):
                if self.stop.is_set():
                    break
                await asyncio.sleep(.1)

    def _published_commit(self, day):
        root = self.derived.get_generation(day)
        if root is None:
            return None
        versions = self.derived.generation_info(day, root)["versions"]
        if ({k: v for k, v in versions.items() if k != "timeline"} != VERSIONS
                or versions.get("timeline") not in (None, RULE_VERSION)):
            return None
        return next(v["commit_seq"] for v in root["raw_watermarks"]
                    if v["source_id"] == str(day.source_id) and v["day"] == day.day.isoformat())

    async def _cycle(self, loop):
        await asyncio.to_thread(self.cache_jobs.tick)
        days, published = await asyncio.to_thread(self.derived.cache.replay_catalog)
        watermarks = await asyncio.to_thread(self.raw.get_watermarks, days)
        for item in watermarks:
            key = item["source_id"], item["day"]
            # A deleted day can reappear between polls with the very same
            # commit number. Its old progress is useless without a published root.
            if key not in published:
                self.completed.pop(key, None)
                continue
            if key not in self.completed:
                commit = await asyncio.to_thread(self._published_commit, DayRef(*key))
                if commit is not None:
                    self.completed[key] = commit
        pending = await asyncio.to_thread(self.changed_days, watermarks)
        self.health["pending_days"] = len(pending)
        staged, failed = [], False
        try:
            for offset in range(0, len(pending), 2):
                if self.stop.is_set():
                    return
                batch = pending[offset:offset+2]
                self.health["active"] = len(batch)
                replay = partial(self.replay_day, follow=True)
                results = await asyncio.gather(*(loop.run_in_executor(self.executor, replay, item)
                                                 for item in batch), return_exceptions=True)
                for result in results:
                    if isinstance(result, BaseException):
                        failed = True
                        self.health["failed_count"] += 1
                        self.health["last_error"] = result.code if isinstance(result, AppError) else "internal"
                    elif result:
                        staged.append(result)
                    else:
                        failed = True
                self.health["active"] = 0
                self.changed()
            if staged and not failed and not self.stop.is_set():
                await loop.run_in_executor(self.executor, self.publish_available, staged)
                for item in staged:
                    key = item["source_id"], item["day"]
                    self.completed[key] = next(v["commit_seq"] for v in item["generation_ref"]["raw_watermarks"]
                                               if (v["source_id"], v["day"]) == key)
                self.changed()
            present = {(item["source_id"], item["day"]) for item in watermarks}
            self.completed = {key: value for key, value in self.completed.items() if key in present}
        finally:
            self.discard(staged)

    def discard(self, roots):
        for root in roots:
            try:
                self.derived.retire_generation(DayRef(root["source_id"], root["day"]), root["generation_ref"]["generation_id"], raw=self.raw)
            except AppError as error:
                if error.code not in {"busy", "day_busy"}:
                    raise

    def changed_days(self, watermarks):
        # Closing a recorder appends a normal run-end fact. It changes no
        # exchange, so keep the existing valid root instead of rebuilding the
        # entire tool conversation at every restart. Recovery/headers/body and
        # every other fact remain inputs that require replay.
        with FactReadSession(self.raw) as facts:
            for item in watermarks:
                key = item["source_id"], item["day"]
                previous = self.completed.get(key)
                if previous is not None and previous < item["commit_seq"]:
                    if not facts.exchange_changes(DayRef(*key), previous, item["commit_seq"]):
                        self.completed[key] = item["commit_seq"]
        return [item for item in watermarks if self.completed.get((item["source_id"], item["day"])) != item["commit_seq"]]

    def publish_available(self, staged):
        """Publish protocol without heating cold history; never claim full timeline."""
        by_source = {}
        for item in staged:
            by_source.setdefault(item["source_id"], []).append(item)
        for source, batch in by_source.items():
            staged_days = {r["day"] for r in batch}
            days = [DayRef(r["source_id"], r["day"]) for r in self.raw.get_days()
                    if r["state"] == "ready" and r["source_id"] == source]
            available = all(day.day.isoformat() in staged_days or self.derived.get_generation(day) is not None for day in days)
            if available:
                self.timeline.refresh(batch, source_ids={source})
            else:
                self.derived.publish_roots(batch)

    def replay_day(self, watermark, *, force=False, follow=False):
        """Return a completed PRIVATE root; only TimelinePublisher activates it."""
        created = []
        result = None
        try:
            with self.derived.read_session(), FactReadSession(self.raw) as facts:
                staged = self._replay_day(watermark, force, created, facts)
                if staged and follow and not force and self.check_work():
                    staged = self._include_arrivals(staged, watermark, facts)
                result = staged
            return result
        finally:
            if not result:
                self.discard(created)

    def _day_context(self, day, watermark):
        return {"catalog_revision": self.raw.catalog.revision, "resolved_days": [day.to_dict()],
                "commit_seq": [watermark]}

    def _include_arrivals(self, staged, watermark, facts):
        # Only background replay can extend its private revision. Freeze once
        # more before the timeline pass, never chase a moving writer.
        day = DayRef(watermark["source_id"], watermark["day"])
        seq = facts.watermark(day)
        if seq <= watermark["commit_seq"]:
            return staged
        context = self._day_context(day, watermark | {"commit_seq": seq})
        if not facts.replay_catalog_ready(context):
            return staged
        root = staged["generation_ref"]
        return self._append_day(day, context, root["generation_id"], root, facts)

    def _replay_day(self, watermark, force, created, facts):
        day = DayRef(watermark["source_id"], watermark["day"])
        context = self._day_context(day, watermark)
        # Raw commit precedes catalog confirmation. Retry this ordinary writer
        # gap without publishing or marking its watermark complete; no parser
        # failure has occurred.
        if not facts.replay_catalog_ready(context):
            return False
        root = self.derived.get_generation(day)
        info = self.derived.generation_info(day, root) if root else None
        reusable = info and ("timeline" not in info["capabilities"] or self.derived.cache.timeline_ready({str(day.source_id)}))
        if (not force and reusable and {k: v for k, v in info["versions"].items() if k != "timeline"} == VERSIONS
                and self.derived.at_head(day, root)):
            generation = root["generation_id"]
        else:
            generation = self.derived.create_generation(day, VERSIONS, ("protocol", "search"))
            created.append(day.to_dict() | {"generation_ref": {"generation_id": generation}})
            root = None
        return self._append_day(day, context, generation, root, facts)

    def _append_day(self, day, context, generation, root, facts):
        watermark = context["commit_seq"][0]
        vector = {(v["source_id"], v["day"]): v for v in root["raw_watermarks"]} if root else {}
        key = watermark["source_id"], watermark["day"]
        after = vector.get(key, {}).get("commit_seq")
        vector[key] = watermark
        vector = sorted(vector.values(), key=lambda v: (v["source_id"], v["day"]))
        published = root
        batches = facts.replay_batches(context, day, after)
        while self.check_work():
            records = next(batches, None)
            if not records:
                # Run-end commits can advance the watermark without changing a row.
                if root is None or root["raw_watermarks"] != vector:
                    root = self.derived.publish_revision(day, generation, entities=[], raw_watermarks=vector, activate=False)
                return day.to_dict() | {"generation_ref": root}
            entities = []
            with self.derived.content_batch(day, generation) as batch:
                for record in records:
                    if not self.check_work():
                        return False
                    fingerprint = hashlib.sha256(canonical({key: record[key] for key in
                        ("events", "headers", "body", "capture_state", "status_code", "transport_end")})).hexdigest()
                    previous = None
                    if published:
                        try:
                            previous = self.derived.read_entity(day, "protocol", record["step_id"], published)
                        except AppError as error:
                            if error.code != "not_found":
                                raise
                    if previous and previous.get("raw_fingerprint") == fingerprint:
                        continue
                    parsed = self.parse_record(record, day, generation, watermark["commit_seq"], sink=ContentSink(batch), facts=facts)
                    entities.append({"kind": "protocol", "id": record["step_id"],
                                     "data": {"raw_fingerprint": fingerprint, "normalized": parsed}})
            if entities:
                root = self.derived.publish_revision(day, generation, entities=entities, raw_watermarks=vector, activate=False)
                self.search.publish_many(day, root, ((entity["id"], search_occurrences(entity["data"]["normalized"])) for entity in entities))
        return False

    def validate_rebuild(self, record):
        try:
            args = record["args_safe"]
            ready = {(r["source_id"], r["day"]) for r in self.raw.get_days() if r["state"] == "ready"}
            return all((args["source_id"], day) in ready for day in args["dates"])
        except (KeyError, AppError):
            return False

    def rebuild(self, days, job, *, timeline=True):
        """Management callback; protocol checkpoints survive interruption safely."""
        while not self.publication_lock.acquire(timeout=.1):
            job.checkpoint("process", 0, unit="items")
            if self.stop.is_set():
                from ccwa.query.jobs import JobInterrupted
                raise JobInterrupted()
        staged = []
        try:
            saved_parts = job.parts()
            part_hashes = {part["part_no"]: part["input_hash"] for part in saved_parts}
            parts = {part["part_no"]: json.loads(part["result_ref_json"]) for part in saved_parts
                     if part["state"] == "succeeded" and part["result_ref_json"]}
            if 0 in parts:
                watermarks = parts[0]["watermarks"]
            else:
                wanted = {(str(day.source_id), day.day.isoformat()) for day in days}
                sources = {source for source, _ in wanted}
                selected = [DayRef(r["source_id"], r["day"]) for r in self.raw.get_days() if r["state"] == "ready"
                    and ((r["source_id"], r["day"]) in wanted or (timeline and r["source_id"] in sources
                        and self.derived.get_generation(DayRef(r["source_id"], r["day"])) is None))]
                watermarks = self.raw.get_watermarks(selected)
                job.save_part(0, hashlib.sha256(canonical([day.to_dict() for day in days])).hexdigest(), {"watermarks": watermarks})
            completed = {}
            for index, item in enumerate(watermarks):
                job.checkpoint("process", index, len(watermarks), unit="items")
                key = item["source_id"], item["day"]
                if not timeline:
                    # A session query may have rebuilt this day while we waited.
                    # Publishing a protocol-only root would invalidate its timeline.
                    current = self._published_commit(DayRef(*key))
                    if current is not None and current >= item["commit_seq"]:
                        continue
                last_check = [0.0]
                def progress():
                    if time.monotonic()-last_check[0] >= .1:
                        job.checkpoint("process", index, len(watermarks), unit="items")
                        last_check[0] = time.monotonic()
                self.local.checkpoint = progress
                cached = parts.get(index+1)
                if cached:
                    root = cached["root"]
                    try:
                        day = DayRef(root["source_id"], root["day"])
                        self.derived.validate_ref(day, root["generation_ref"])
                        info = self.derived.generation_info(day, root["generation_ref"])
                        if {k: v for k, v in info["versions"].items() if k != "timeline"} != VERSIONS:
                            cached = None
                    except AppError as error:
                        if error.code not in {"source_unavailable", "not_found"}:
                            raise
                        cached = None
                if not cached:
                    root = self.replay_day(item, force=True)
                    if not root:
                        raise AppError("busy")
                    # The task's frozen input identity is immutable across an
                    # upgrade. Replace only its derived result; every restored
                    # root is checked against the current versions above.
                    input_hash = part_hashes.get(index+1) or hashlib.sha256(canonical(item | {"versions": VERSIONS})).hexdigest()
                    job.save_part(index+1, input_hash, {"root": root})
                staged.append(root)
                completed[key] = item["commit_seq"]
            last = [0.0]
            self.local.checkpoint = None
            def checkpoint():
                if time.monotonic()-last[0] >= .1:
                    job.checkpoint("process", len(watermarks), len(watermarks), unit="items")
                    last[0] = time.monotonic()
                if self.stop.is_set():
                    from ccwa.query.jobs import JobInterrupted
                    raise JobInterrupted()
                return True
            publisher = TimelinePublisher(self.raw, self.derived, checkpoint=checkpoint,
                before_publish=lambda: job.checkpoint("publish", 0, 1, unit="items", cancellable=False))
            if timeline:
                result = publisher.refresh(staged, source_ids={str(day.source_id) for day in days})
            else:
                job.checkpoint("publish", 0, 1, unit="items", cancellable=False)
                if staged:
                    self.derived.publish_roots(staged)
                result = {"steps": None, "roots": staged}
            self.completed.update(completed)
            job.checkpoint("publish", 1, 1, unit="items", cancellable=False)
            self.discard(staged)
            self.changed()
            return {"kind": "storage_rebuild", "steps": result["steps"], "roots": result["roots"]}
        finally:
            # Unpublished protocol checkpoints remain available for an explicit
            # retry; TimelinePublisher reclaims only its failed output candidates.
            self.local.checkpoint = None
            self.publication_lock.release()

    def check_work(self):
        check = getattr(self.local, "checkpoint", None)
        if self.stop.is_set():
            if check:
                from ccwa.query.jobs import JobInterrupted
                raise JobInterrupted()
            return False
        if check:
            check()
        return True

    def parse_record(self, record, day, generation, watermark, *, sink=None, facts=None):
        if sink is None:
            with self.derived.content_batch(day, generation) as batch, FactReadSession(self.raw) as reader:
                return self.parse_record(record, day, generation, watermark, sink=ContentSink(batch), facts=reader)
        streams = {direction: facts.iter_wire(record["step_id"], direction, watermark, _record=record)
                   for direction in ("request", "response")}
        def chunks(direction):
            try:
                for item in streams[direction]:
                    if not self.check_work():
                        return
                    yield WireChunk(item["bytes"], item["raw_offset"], item["arrival_seq"])
            except AppError as error:
                if error.code != "raw_range_missing":
                    raise
                # Stop at the first gap; never splice non-contiguous JSON bytes.
                return
        def headers(direction):
            return tuple((item["name"], item["value_safe"]) for item in record["headers"].get(direction, ()))
        try:
            exchange = ExchangeInput(decode_step_id(record["step_id"]), chunks("request"), chunks("response"),
                path=record["request_target_safe"], request_headers=headers("request"), response_headers=headers("response"),
                upstream=record["upstream_safe"], status_code=record["status_code"],
                request_complete=record["body"]["request"]["capture_state"] == "complete",
                response_complete=record["body"]["response"]["capture_state"] == "complete",
                generation_id=generation, raw_watermark=watermark,
                request_bytes=record["body"]["request"]["available_end"],
                response_bytes=record["body"]["response"]["available_end"])
            return parse_exchange(exchange, content_sink=sink, checkpoint=self.check_work).to_dict()
        finally:
            for stream in streams.values():
                stream.close()
