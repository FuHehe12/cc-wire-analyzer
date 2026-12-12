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


@pytest.mark.parametrize("state,connections,expected", [
    ("future_pausing_state", 3, "unknown"), (None, -1, None), ({"invalid": "shape"}, True, None)])
def test_peer_runtime_extensions_do_not_break_strict_system_output(tmp_path, monkeypatch, state, connections, expected):
    from ccwa.core.schema import json_value, validate_json
    from ccwa.query.registry import Registry
    from ccwa.query.system_contracts import register_system
    value = {"instance_id": "peer", "boot_id": "boot", "pid": 20, "port": 5150,
             "version": "next", "started_at": "today"}
    monkeypatch.setattr(system_info, "records", lambda path: ([value], False))
    async def verify(record):
        return {"recording_state": state, "active_connections": connections, "active_lines": connections}
    monkeypatch.setattr(system_info, "verify", verify)
    runtime = SimpleNamespace(instance_id="current", resources=SimpleNamespace(python_version="test", sqlite_version="test"))
    result = asyncio.run(system_info.inspect(SimpleNamespace(home=tmp_path, discovery_home=tmp_path), runtime))
    registry = Registry()
    register_system(registry, lambda _: result, lambda _: {})
    validate_json(json_value(registry.get("ui.system.info").output_schema), result)
    assert result["instances"][0]["recording_state"] == expected
    assert result["instances"][0]["active_connections"] == (3 if connections == 3 else None)
    assert result["instances"][0]["status"] == "online"


def test_deep_peer_payload_or_record_cannot_hide_other_instances(isolated_env, monkeypatch):
    import json
    from uuid import uuid4
    import httpx
    from ccwa.app import discovery
    value = {"instance_id": str(uuid4()), "boot_id": str(uuid4()), "pid": 1, "port": 5150}
    deep = '{"data":' + '['*4000 + '0' + ']'*4000 + '}'
    directory = isolated_env.discovery
    (directory/"broken.json").write_text(deep)
    (directory/"peer.json").write_text(json.dumps(value))
    live = value | {"state": "serving"}
    bodies = iter([deep, json.dumps({"data": live | {"pid": True}}), json.dumps({"data": live})])
    original = httpx.AsyncClient
    def client(**kwargs):
        return original(**kwargs, transport=httpx.MockTransport(lambda _: httpx.Response(200, text=next(bodies))))
    monkeypatch.setattr(httpx, "AsyncClient", client)
    assert system_info.records(directory) == ([value], False)
    assert asyncio.run(discovery.verify(value)) is None
    assert asyncio.run(discovery.verify(value)) is None
    assert asyncio.run(discovery.discover(directory))[0]["online"] is True
