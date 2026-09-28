# feature_ids: APP-03, APP-04, REC-09
"""Runtime DTO and the only mutable service state owner."""
from datetime import datetime, timezone
import os
from uuid import uuid4

from ccwa.app.resources import Resources


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Runtime:
    def __init__(self, instance_id: str, resources: Resources, mode: str, previous_exit: dict | None):
        self.instance_id = instance_id
        self.boot_id = str(uuid4())
        self.resources = resources
        self.mode = mode
        self.previous_exit = previous_exit
        self.pid = os.getpid()
        self.port = 0
        self.started_at = utc_now()
        self.revision = 1
        self.state = "starting"
        self.capture_view = None

    def changed(self) -> None:
        self.revision += 1

    def transition(self, state: str) -> None:
        self.state = state
        self.changed()

    def record(self) -> dict:
        return {"instance_id": self.instance_id, "boot_id": self.boot_id,
                "pid": self.pid, "port": self.port, "version": self.resources.version,
                "started_at": self.started_at}

    def view(self) -> dict:
        result = {**self.record(), "runtime_revision": self.revision, "mode": self.mode,
                "state": self.state, "recording_state": "stopped", "recording_sessions": [],
                "active_connections": 0, "active_lines": 0, "config_revision": 0,
                "catalog_revision": 0, "capabilities": ["guide.read", "runtime.get"],
                "health": {"runtime": {"python_version": self.resources.python_version,
                                       "sqlite_version": self.resources.sqlite_version},
                           "recording": "not_implemented"}, "previous_exit": self.previous_exit}
        if self.capture_view is not None:
            capture = self.capture_view()
            result["health"].update(capture.pop("health", {}))
            result.update(capture)
        return result


def runtime_schema() -> dict:
    from ccwa.app.recording import session_schema
    text = {"type": "string"}
    count = {"type": "integer", "minimum": 0}
    properties = {name: text for name in ("instance_id", "boot_id", "version", "started_at")}
    properties.update({name: count for name in ("pid", "port", "runtime_revision", "active_connections",
                                               "active_lines", "config_revision", "catalog_revision")})
    properties.update({"mode": {"enum": ["desktop", "serve"]},
                       "state": {"enum": ["starting", "serving", "draining", "stopped", "degraded"]},
                       "recording_state": {"enum": ["stopped", "starting", "recording", "stopping", "faulted"]},
                       "recording_sessions": {"type": "array", "items": session_schema()},
                       "capabilities": {"type": "array", "items": text},
                       "health": {"type": "object", "additionalProperties": False,
                                  "required": ["runtime", "recording"],
                                  "properties": {"recording": {"enum": ["not_implemented", "healthy", "degraded"]},
                                                 "capture": {"type": "object"},
                                                 "derivation": {"type": "object"},
                                                 "clients": {"type": "object"},
                                                 "retention": {"type": "object"},
                                                 "restore": {"type": ["object", "null"]},
                                                 "upstreams": {"type":"array", "items":{"type":"object"}},
                                                 "runtime": {"type": "object", "additionalProperties": False,
                                                             "required": ["python_version", "sqlite_version"],
                                                             "properties": {"python_version": text, "sqlite_version": text}}}},
                       "previous_exit": {"oneOf": [{"type": "null"},
                                                   {"type": "object", "additionalProperties": False,
                                                    "required": ["reason", "at"],
                                                    "properties": {"reason": {"enum": ["clean", "unclean", "startup_failed"]}, "at": text}}]}})
    return {"type": "object", "additionalProperties": False,
            "required": list(properties), "properties": properties}


def envelope(data: dict) -> dict:
    """Runtime/help have no recording scope or pagination."""
    return {"data": data, "coverage": {"selected": 0, "scanned": 0, "parsed": 0, "partial": 0,
                                       "unavailable": 0, "pending": 0, "complete": True, "reasons": []},
            "truncated": False, "next": {"page": None, "parts": []},
            "as_of": utc_now(), "snapshot_id": None}
