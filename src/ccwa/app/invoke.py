# feature_ids: APP-04, NFR-07, CON-02, REC-01
"""Authorize, reserve durably, then invoke; replay precedes revision checks."""
import asyncio
from uuid import UUID, uuid4

from ccwa.core.errors import AppError, bad_parameter


async def invoke(services, spec, params, body, context, key):
    try:
        if not isinstance(key, str) or str(UUID(key)) != key.lower():
            raise ValueError
    except ValueError:
        raise bad_parameter("Idempotency-Key", "uuid_required") from None
    services.registry.validate_params(spec.operation_id, params)
    services.registry.validate_body(spec.operation_id, body)
    store = services.capture.artifacts
    reservation = await asyncio.to_thread(store.idem_begin, context["principal"], spec.operation_id, key,
        {"params": params, "body": body, "path": context["path"]})
    if reservation.state == "replay":
        return reservation.response
    if reservation.state == "in_progress":
        raise AppError("busy")
    if reservation.state == "outcome_unknown":
        raise AppError("outcome_unknown")
    try:
        result = await services.registry.execute_call(spec.operation_id, params, body=body,
            context=context | {"reservation": reservation})
        accepted = isinstance(result, dict) and "job_id" in result and result.get("state") in ("queued", "running", "cancelling")
        response = {"status": 202 if accepted else 200, "data": result}
    except AppError as error:
        response = {"status": error.http_status, "error": error.to_dict(str(uuid4()))}
    except BaseException:
        await asyncio.shield(asyncio.to_thread(store.idem_unknown, reservation))
        raise
    # Unexpected failures leave the durable reservation unresolved. Recovery
    # never retries a potentially completed external side effect automatically.
    await asyncio.to_thread(store.idem_complete, reservation, response)
    return response
