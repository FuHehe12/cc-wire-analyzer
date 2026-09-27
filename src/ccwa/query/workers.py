# feature_ids: PRO-01, PRO-02, PRO-05, REC-04, NFR-04
"""Two bounded replay workers; raw capture never waits for derived work."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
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


VERSIONS = {"schema": 1, "parser": PARSER_VERSION, "dialect": DIALECT_VERSION,
            "known_set": KNOWN_SET_VERSION, "search": SEARCH_VERSION}


class ContentSink:
    def __init__(self, batch):
        self.batch = batch

    def put(self, ref, chunks):
        self.batch.put(to_dict(ref), chunks)


class ReplayWorkers:
    def __init__(self, raw, derived, changed):
        self.raw, self.derived, self.changed = raw, derived, changed
        self.search = SearchIndex(derived)
        self.stop = threading.Event()
        self.publication_lock = threading.Lock()
        self.executor = None
        self.task = None
        self.completed = {}
        self.health = {"active": 0, "pending_days": 0, "failed_count": 0, "last_error": None}
        self.timeline = TimelinePublisher(raw, derived, checkpoint=lambda: not self.stop.is_set())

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

    async def _cycle(self, loop):
        watermarks = await asyncio.to_thread(self.raw.get_watermarks)
        pending = [item for item in watermarks if self.completed.get((item["source_id"], item["day"])) != item["commit_seq"]]
        self.health["pending_days"] = len(pending)
        staged, failed = [], False
        try:
            for offset in range(0, len(pending), 2):
                if self.stop.is_set():
                    return
                batch = pending[offset:offset+2]
                self.health["active"] = len(batch)
                results = await asyncio.gather(*(loop.run_in_executor(self.executor, self.replay_day, item)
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
                await loop.run_in_executor(self.executor, self.timeline.refresh, staged)
                for item in pending:
                    self.completed[item["source_id"], item["day"]] = item["commit_seq"]
                self.changed()
            present = {(item["source_id"], item["day"]) for item in watermarks}
            self.completed = {key: value for key, value in self.completed.items() if key in present}
        finally:
            self.discard(staged)

    def discard(self, roots):
        for root in roots:
            try:
                self.derived.retire_generation(DayRef(root["source_id"], root["day"]), root["generation_ref"]["generation_id"])
            except AppError as error:
                if error.code not in {"busy", "day_busy"}:
                    raise

    def replay_day(self, watermark, *, force=False):
        """Return a completed PRIVATE root; only TimelinePublisher activates it."""
        created = []
        result = None
        try:
            with self.derived.read_session(), FactReadSession(self.raw) as facts:
                result = self._replay_day(watermark, force, created, facts)
            return result
        finally:
            if not result:
                self.discard(created)

    def _replay_day(self, watermark, force, created, facts):
        day = DayRef(watermark["source_id"], watermark["day"])
        root = self.derived.get_generation(day)
        info = self.derived.generation_info(day, root) if root else None
        if not force and info and {k: v for k, v in info["versions"].items() if k != "timeline"} == VERSIONS:
            generation = root["generation_id"]
        else:
            generation = self.derived.create_generation(day, VERSIONS, ("protocol", "search"))
            created.append(day.to_dict() | {"generation_ref": {"generation_id": generation}})
            root = None
        vector = {(v["source_id"], v["day"]): v for v in root["raw_watermarks"]} if root else {}
        vector[watermark["source_id"], watermark["day"]] = watermark
        vector = sorted(vector.values(), key=lambda v: (v["source_id"], v["day"]))
        context = {"catalog_revision": self.raw.catalog.revision, "resolved_days": [day.to_dict()],
                   "commit_seq": [watermark]}
        before = None
        while not self.stop.is_set():
            records = facts.list_records_at(context, limit=32, before_ingest_seq=before)
            if not records:
                # Run-end commits can advance the watermark without changing a row.
                if root is None or root["raw_watermarks"] != vector:
                    root = self.derived.publish_revision(day, generation, entities=[], raw_watermarks=vector, activate=False)
                return day.to_dict() | {"generation_ref": root}
            entities = []
            with self.derived.content_batch(day, generation) as batch:
                for record in records:
                    if self.stop.is_set():
                        return False
                    fingerprint = hashlib.sha256(canonical({key: record[key] for key in
                        ("events", "headers", "body", "capture_state", "status_code", "transport_end")})).hexdigest()
                    previous = None
                    if root:
                        try:
                            previous = self.derived.read_entity(day, "protocol", record["step_id"], root)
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
            before = records[-1]["ingest_seq"]
        return False

    def validate_rebuild(self, record):
        try:
            args = record["args_safe"]
            ready = {(r["source_id"], r["day"]) for r in self.raw.get_days() if r["state"] == "ready"}
            return all((args["source_id"], day) in ready for day in args["dates"])
        except (KeyError, AppError):
            return False

    def rebuild(self, days, job):
        """Management callback; protocol checkpoints survive interruption safely."""
        while not self.publication_lock.acquire(timeout=.1):
            job.checkpoint("process", 0, unit="items")
            if self.stop.is_set():
                raise AppError("busy")
        staged = []
        try:
            parts = {part["part_no"]: json.loads(part["result_ref_json"]) for part in job.parts()
                     if part["state"] == "succeeded" and part["result_ref_json"]}
            if 0 in parts:
                watermarks = parts[0]["watermarks"]
            else:
                wanted = {(str(day.source_id), day.day.isoformat()) for day in days}
                watermarks = [item for item in self.raw.get_watermarks() if (item["source_id"], item["day"]) in wanted
                    or self.derived.get_generation(DayRef(item["source_id"], item["day"])) is None]
                job.save_part(0, hashlib.sha256(canonical([day.to_dict() for day in days])).hexdigest(), {"watermarks": watermarks})
            for index, item in enumerate(watermarks):
                job.checkpoint("process", index, len(watermarks), unit="items")
                cached = parts.get(index+1)
                if cached:
                    root = cached["root"]
                    self.derived.validate_ref(DayRef(root["source_id"], root["day"]), root["generation_ref"])
                else:
                    root = self.replay_day(item, force=True)
                    if not root:
                        raise AppError("busy")
                    job.save_part(index+1, hashlib.sha256(canonical(item | {"versions": VERSIONS})).hexdigest(), {"root": root})
                staged.append(root)
            last = [0.0]
            def checkpoint():
                if time.monotonic()-last[0] >= .1:
                    job.checkpoint("process", len(watermarks), len(watermarks), unit="items")
                    last[0] = time.monotonic()
                return not self.stop.is_set()
            publisher = TimelinePublisher(self.raw, self.derived, checkpoint=checkpoint,
                before_publish=lambda: job.checkpoint("publish", 0, 1, unit="items", cancellable=False))
            result = publisher.refresh(staged)
            for item in watermarks:
                self.completed[item["source_id"], item["day"]] = item["commit_seq"]
            job.checkpoint("publish", 1, 1, unit="items", cancellable=False)
            self.discard(staged)
            self.changed()
            return {"kind": "storage_rebuild", "steps": result["steps"], "roots": result["roots"]}
        finally:
            # Unpublished protocol checkpoints remain available for an explicit
            # retry; TimelinePublisher reclaims only its failed output candidates.
            self.publication_lock.release()

    def parse_record(self, record, day, generation, watermark, *, sink=None, facts=None):
        if sink is None:
            with self.derived.content_batch(day, generation) as batch, FactReadSession(self.raw) as reader:
                return self.parse_record(record, day, generation, watermark, sink=ContentSink(batch), facts=reader)
        streams = {direction: facts.iter_wire(record["step_id"], direction, watermark)
                   for direction in ("request", "response")}
        def chunks(direction):
            try:
                for item in streams[direction]:
                    if self.stop.is_set():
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
            return parse_exchange(exchange, content_sink=sink,
                                  checkpoint=lambda: not self.stop.is_set()).to_dict()
        finally:
            for stream in streams.values():
                stream.close()
