# feature_ids: APP-03, NFR-07
"""Read fixed application directories and probe bounded local discovery records."""
import asyncio
import os
import sys

from ccwa.app.discovery import valid_record, verify
from ccwa.app.files import read_json
from ccwa.query.system_contracts import PEER_RECORDING_STATES


def peer_state(live):
    """Keep our DTO strict while reading an independently versioned peer."""
    state = live.get("recording_state") if live else None
    result = {"recording_state": state if isinstance(state, str) and state in PEER_RECORDING_STATES
              else "unknown" if isinstance(state, str) else None}
    for name in ("active_connections", "active_lines"):
        value = live.get(name) if live else None
        result[name] = value if type(value) is int and value >= 0 else None
    return result


def records(directory):
    result, truncated = [], False
    with os.scandir(directory) as entries:
        for entry in entries:
            if not entry.name.endswith(".json") or not entry.is_file(follow_symlinks=False):
                continue
            if len(result) >= 256:
                truncated = True
                break
            try:
                value = read_json(directory/entry.name)
                if valid_record(value):
                    result.append(value)
            except (OSError, ValueError, RecursionError):
                continue
    return sorted(result, key=lambda value: value["instance_id"]), truncated


async def inspect(config, runtime):
    values, truncated = await asyncio.to_thread(records, config.discovery_home)
    semaphore = asyncio.Semaphore(8)
    async def check(value):
        async with semaphore:
            return await verify(value)
    tasks = [asyncio.create_task(check(value)) for value in values]
    pending = set()
    try:
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=2)
        result = []
        for value, task in zip(values, tasks):
            live = None if task in pending else task.result()
            status = "unchecked" if task in pending else "online" if live else "unreachable"
            result.append({**{key: value[key] for key in ("instance_id", "boot_id", "pid", "port")},
                **{key: value.get(key) if isinstance(value.get(key), str) else None for key in ("version", "started_at")},
                **peer_state(live),
                "status": status, "current": value["instance_id"] == runtime.instance_id})
        return {"home": str(config.home), "logs": str(config.home/"logs"), "discovery_home": str(config.discovery_home),
            "platform": sys.platform, "python_version": runtime.resources.python_version,
            "sqlite_version": runtime.resources.sqlite_version, "instances": result, "truncated": truncated}
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
