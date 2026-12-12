# feature_ids: APP-03, APP-04, NFR-07
"""Verify local discovery records; never follow record-supplied URLs."""
from pathlib import Path
from uuid import UUID

from ccwa.app.files import read_json


def valid_record(record: object) -> bool:
    if not isinstance(record, dict):
        return False
    try:
        for key in ("instance_id", "boot_id"):
            if str(UUID(record[key])) != record[key]:
                return False
        return (type(record["port"]) is int and 1024 <= record["port"] <= 65535
                and type(record["pid"]) is int and record["pid"] > 0)
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


async def verify(record: object) -> dict | None:
    if not valid_record(record):
        return None
    import httpx
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=0.5, follow_redirects=False) as client:
            async with client.stream("GET", f"http://127.0.0.1:{record['port']}/api/runtime") as response:
                if response.status_code != 200:
                    return None
                raw = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    raw.extend(chunk)
                    if len(raw) > 65536:
                        return None
                import json
                data = json.loads(raw).get("data")
        if (valid_record(data) and data.get("state") == "serving"
                and all(data.get(key) == record[key] for key in ("instance_id", "boot_id", "pid", "port"))):
            return data
    except (httpx.HTTPError, ValueError, AttributeError, RecursionError):
        return None
    return None


async def discover(directory: Path) -> list[dict]:
    output = []
    for path in sorted(directory.glob("*.json"))[:256]:
        try:
            record = read_json(path)
        except (OSError, ValueError, RecursionError):
            continue
        if not valid_record(record):
            continue
        verified = await verify(record)
        public = {key: record.get(key) for key in ("instance_id", "boot_id", "pid", "port", "version", "started_at")}
        output.append({**public, "online": verified is not None})
    return output
