"""A0-01: cleanup failure must not allow a second data-directory owner."""
import asyncio

import pytest

from ccwa.app.config import load_config
from ccwa.app.resources import Resources
from ccwa.app.services import build_services
from ccwa.app.files import HomeLock
from ccwa.core.errors import AppError


def test_runner_cleanup_failure_closes_listener_and_preserves_retryable_ownership(tmp_path):
    config = load_config({"CCWA_V05_HOME": str(tmp_path / "v05"),
                          "CCWA_V05_DISCOVERY_HOME": str(tmp_path / "discovery")},
                         user_home=tmp_path / "user", temp_home=tmp_path)
    config.home.mkdir()
    services = build_services(config, Resources("dev", "3.13.13", "3.53.1"))
    assert services.lock.acquire()
    services.owns_home = True

    class Runner:
        attempts = 0
        async def cleanup(self):
            self.attempts += 1
            if self.attempts == 1:
                raise OSError("synthetic cleanup failure")

    class Listener:
        closed = False
        def close(self):
            self.closed = True

    services.runner = Runner()
    listener = Listener()
    services.listener = listener
    other = HomeLock(config.home / "service.lock")
    try:
        with pytest.raises(AppError):
            asyncio.run(services.close())
        assert listener.closed
        assert services.owns_home
        assert not other.acquire()
        asyncio.run(services.close())
        assert not services.owns_home
        assert other.acquire()
    finally:
        other.close()
        services.lock.close()
