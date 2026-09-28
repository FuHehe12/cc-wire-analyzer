# feature_ids: APP-03
"""Report a verified peer's live recording state, never inferred from discovery."""
import asyncio
from types import SimpleNamespace

import pytest

from ccwa.app import system_info

pytestmark = pytest.mark.unit


def test_other_instance_retains_live_state_and_unreachable_remains_unknown(tmp_path, monkeypatch):
    values = [{"instance_id": str(i), "boot_id": str(i), "pid": 20+i, "port": 5150+i,
               "version": "dev", "started_at": "today"} for i in range(2)]
    monkeypatch.setattr(system_info, "records", lambda path: (values, False))
    async def verify(value):
        return {"recording_state": "recording", "active_connections": 3, "active_lines": 2} if value["instance_id"] == "0" else None
    monkeypatch.setattr(system_info, "verify", verify)
    runtime = SimpleNamespace(instance_id="0", resources=SimpleNamespace(python_version="test", sqlite_version="test"))
    config = SimpleNamespace(home=tmp_path, discovery_home=tmp_path)
    items = asyncio.run(system_info.inspect(config, runtime))["instances"]
    assert items[0]["recording_state"] == "recording"
    assert items[0]["active_connections"] == 3
    assert items[0]["active_lines"] == 2
    assert items[1]["recording_state"] is None
    assert items[1]["active_connections"] is None
