# feature_ids: TOOL-02, TOOL-06, NFR-07, NFR-08
"""UI-only, resumable model jobs over independently verified source segments."""
import asyncio
import hashlib

from ccwa.analysis.model_text import PROMPT_VERSION, segments, prompt, profile_fingerprint
from ccwa.core.errors import AppError
from ccwa.query.jobs import JobCancelled, JobInterrupted
from ccwa.query.model_input import ModelInput
from ccwa.store.model_results import ModelResults


class ModelService:
    def __init__(self, jobs, reads, snapshots, resolve_profile, resolve_draft, send):
        self.jobs, self.reads = jobs, reads
        self.resolve_profile, self.resolve_draft, self.send = resolve_profile, resolve_draft, send
        self.input = ModelInput(reads, snapshots)
        self.results = ModelResults(jobs.artifacts)

    def start(self):
        self.results.start()
        for operation in ("ui.model.test", "ui.translate", "ui.explain"):
            self.jobs.register(operation, self.run, phases=("prepare", "process", "publish"),
                external=True, recoverable=True, validate_retry=self.validate_retry)
        return self

    def validate_retry(self, record):
        profile, revision = self.resolve_profile(record["args_safe"]["profile_id"])
        return revision == record["settings_revision"] and profile_fingerprint(profile) == record["input_snapshot"]["profile_fingerprint"]

    async def execute(self, operation, arguments):
        return await asyncio.to_thread(self.submit, operation, arguments)

    def submit(self, operation, arguments):
        body, context = dict(arguments["_body"]), arguments["_context"]
        draft = body.pop("draft_override", None)
        profile, revision = self.resolve_draft(body["profile_id"], draft) if draft is not None else self.resolve_profile(body["profile_id"])
        body["chunk_chars"] = body.get("chunk_chars", profile["chunk_chars"])
        reference = body.get("part_ref", {})
        ref = {"type": "snapshot", "id": reference["prompt_snapshot_id"]} if "prompt_snapshot_id" in reference else (
            {"type": "step", "id": reference["step_id"]} if "step_id" in reference else {"type": "model_profile", "id": body["profile_id"]})
        return self.jobs.submit(context["reservation"], args_safe=body, object_ref=ref,
            input_snapshot={"profile_fingerprint": profile_fingerprint(profile), "prompt_version": PROMPT_VERSION},
            settings_revision=revision, control_session_id=context.get("owner"), unit="parts",
            transient={"profile": profile} if draft is not None else None)

    async def run(self, context, body):
        context.checkpoint("prepare", 0, unit="parts")
        record = self.jobs.artifacts.get_job(context.job_id)
        if context.transient:
            profile = dict(context.transient["profile"])
        else:
            if not self.validate_retry(record):
                raise AppError("revision_conflict", details={"reason": "model_settings_changed"})
            profile, _ = self.resolve_profile(body["profile_id"])
        mode = {"ui.model.test": "test", "ui.translate": "translate", "ui.explain": "explain"}[context.operation_id]
        reference = body.get("part_ref", {})
        source_hash = reference.get("text_sha256", hashlib.sha256(b"connection test").hexdigest())
        metadata = {"source_hash": source_hash, "mode": mode, "target_language": body.get("target_language"),
            "model": profile["model"], "profile_id": body["profile_id"], "model_fingerprint": profile_fingerprint(profile),
            "prompt_version": PROMPT_VERSION, "source_ref": reference}
        blocks = iter(["connection test"]) if mode == "test" else self.input.text(reference)
        def checked_blocks():
            for block in blocks:
                if context.is_cancelled():
                    raise JobCancelled()
                if context.is_interrupted():
                    raise JobInterrupted()
                yield block
        self.results.prepare(context.job_id, metadata, segments(checked_blocks(), body["chunk_chars"]))
        completed, after = 0, -1
        context.checkpoint("process", 0, unit="parts")
        while rows := self.results.rows(context.job_id, after=after, limit=1, roots=True):
            row = rows[0]
            await self.process(context, row, profile, mode, body, depth=0)
            completed, after = completed+1, row["part_no"]
            context.checkpoint("process", completed, unit="parts")
        context.checkpoint("publish", completed, completed, unit="parts", cancellable=False)
        return self.results.complete(context.job_id)

    async def process(self, context, row, profile, mode, body, depth):
        part = row["part_no"]
        if row["state"] == "succeeded":
            return
        if context.is_cancelled():
            raise JobCancelled()
        if row["state"] != "split":
            system, user = prompt(mode, row["input_text"], language=body.get("target_language", "zh"),
                prompt_profile=body.get("prompt_profile", "plain"))
            attempted = False
            def attempt():
                nonlocal attempted
                if context.is_cancelled():
                    raise JobCancelled()
                context.save_part(part, row["input_hash"], state="running")
                attempted = True
            try:
                result = await self.send(profile, system, user, context, attempt)
            except (JobCancelled, JobInterrupted):
                if attempted:
                    self.results.finish_part(context.job_id, part, error={"code": "outcome_unknown"})
                    context.save_part(part, row["input_hash"], state="outcome_unknown")
                raise
            except AppError as error:
                self.results.finish_part(context.job_id, part, error={"code": error.code, "details": dict(error.details)})
                context.save_part(part, row["input_hash"], state="outcome_unknown" if error.code == "outcome_unknown" else "failed")
                raise
            if not result["truncated"]:
                self.results.finish_part(context.job_id, part, result)
                return
            if depth >= 3 or len(row["input_text"]) < 2:
                self.results.finish_part(context.job_id, part, result, error={"code": "output_truncated"})
                raise AppError("output_truncated", details={"part_no": part, "start": row["start"], "end": row["end"]})
            self.results.finish_part(context.job_id, part, result, split=True)
        root, node = divmod(part, 15)
        for child in (root*15+2*node+1, root*15+2*node+2):
            await self.process(context, self.results.segment(context.job_id, child), profile, mode, body, depth+1)
