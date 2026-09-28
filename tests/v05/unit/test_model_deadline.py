"""A stalled external model has a total deadline and is never silently retried."""
import asyncio
import time
from types import SimpleNamespace
import httpx
import pytest
from ccwa.app.model_client import ModelClient
from ccwa.core.errors import AppError


def test_model_total_deadline_marks_dispatched_request_unknown_once():
    attempts = []
    async def stalled(request):
        await asyncio.sleep(10)
    client = ModelClient(True, lambda: (), transport=httpx.MockTransport(stalled), request_timeout=.05)
    context = SimpleNamespace(is_cancelled=lambda: False, is_interrupted=lambda: False)
    profile = {"protocol": "chat", "model": "synthetic", "base_url": "http://127.0.0.1:59997/v1", "secret": ""}
    stamp = time.monotonic()
    with pytest.raises(AppError) as caught:
        asyncio.run(client.send(profile, "system", "data", context, lambda: attempts.append(1)))
    assert caught.value.code == "outcome_unknown"
    assert caught.value.details["reason"] == "model_request_timeout"
    assert attempts == [1] and time.monotonic()-stamp < 2
