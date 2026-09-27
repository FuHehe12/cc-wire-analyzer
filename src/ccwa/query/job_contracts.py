# feature_ids: APP-02, APP-04, TOOL-02, TOOL-06, NFR-07
"""Public Job schemas omit persistence-only inputs, credentials and ownership."""
from ccwa.core.schema import object_schema
from ccwa.query.registry import OperationSpec


def job_schema():
    text = {"type": "string"}
    number = {"type": "integer", "minimum": 0}
    reference = {"type": ["object", "null"]}
    return object_schema({"job_id": {"type": "string", "format": "uuid"}, "operation_id": text,
        "object_ref": reference, "input_revision": {"type": ["string", "integer", "null"]},
        "input_digest": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "settings_revision": {"type": ["integer", "null"], "minimum": 0},
        "created_at": number, "updated_at": number,
        "state": {"enum": ["queued", "running", "cancelling", "succeeded", "failed", "cancelled", "interrupted"]},
        "phase": text, "completed_units": number, "total_units": {"type": ["integer", "null"], "minimum": 0},
        "unit": {"enum": ["bytes", "steps", "parts", "items"]}, "cancellable": {"type": "boolean"},
        "result_ref": reference, "error": reference, "revision": {"type": "integer", "minimum": 1}})


def job_specs():
    empty = object_schema({}, [])
    states = ["queued", "running", "cancelling", "succeeded", "failed", "cancelled", "interrupted"]
    return (
        OperationSpec("jobs.get", "GET", "/api/jobs/{id}", "Read a job with caller permissions.", ("APP-04",), ("Q-01",), empty, job_schema()),
        OperationSpec("ui.jobs.list", "GET", "/api/ui/jobs", "Restore this user's visible jobs.", ("APP-02",), (),
            object_schema({"state": {"enum": states}, "operation_id": {"type": "string", "maxLength": 128},
                           "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, []),
            {"type": "array", "items": job_schema()}, audience="ui", capability="ui"),
        OperationSpec("ui.jobs.cancel", "POST", "/api/ui/jobs/{id}/cancel", "Request cancellation at a safe checkpoint.",
            ("APP-02",), (), empty, job_schema(), audience="ui", capability="ui", input_schema=empty,
            formats=("json",), effect="write", idempotency="required"),
        OperationSpec("ui.jobs.retry", "POST", "/api/ui/jobs/{id}/retry", "Retry permitted unfinished work after validating its input.",
            ("APP-02",), (), empty, job_schema(), audience="ui", capability="ui",
            input_schema=object_schema({"expected_revision": {"type": "integer", "minimum": 1}}),
            formats=("json",), effect="write", idempotency="required"),
    )


def register_jobs(registry, handler):
    for spec in job_specs():
        def invoke(arguments, operation=spec.operation_id):
            return handler(operation, arguments)
        registry.register(spec, invoke)
