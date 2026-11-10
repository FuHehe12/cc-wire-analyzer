# feature_ids: REC-01, CON-03, CON-05, REC-09
"""Recording ownership changes are atomic on the service event-loop thread."""
from uuid import uuid4

from ccwa.app.runtime import utc_now
from ccwa.core.errors import AppError, bad_parameter


class Recording:
    def __init__(self, runtime, routes):
        self.runtime, self.routes = runtime, routes
        self.sessions: dict[str, dict] = {}

    def check_revision(self, revision: int) -> None:
        if revision != self.runtime.revision:
            raise AppError("revision_conflict", details={"runtime_revision": self.runtime.revision})

    def start(self, body: dict, owner: str, *, allow_takeover=False) -> dict:
        self.check_revision(body["expected_runtime_revision"])
        ids = sorted(body["line_ids"])
        if not ids or len(set(ids)) != len(ids):
            raise bad_parameter("line_ids", "unique_nonempty_lines_required")
        lines = [self.routes.resolve(value) for value in ids]
        mode = body["mode"]
        expected = {"takeover"} if mode == "takeover" else {"manual", "launch"}
        if any(line.origin_kind not in expected for line in lines):
            raise bad_parameter("mode", "line_mode_mismatch")
        if mode == "takeover" and not allow_takeover:
            # Takeover requires an available client guard, never a manual
            # fallback.
            raise AppError("capability_unavailable")
        for session in self.sessions.values():
            if session["state"] not in ("recording", "starting", "stopping") or not set(ids).intersection(session["line_ids"]):
                continue
            if session["control_session_id"] != owner:
                raise AppError("recording_owned", details={"recording_session_id": session["recording_session_id"]})
            if ids == session["line_ids"]:
                return dict(session)
            raise AppError("recording_scope_conflict")
        session = {"recording_session_id": str(uuid4()), "control_session_id": owner,
                   "line_ids": ids, "state": "starting" if mode == "takeover" else "recording", "started_at": utc_now()}
        self.routes.capture(ids, owner, session["recording_session_id"])
        if mode == "takeover":
            from dataclasses import replace
            for line_id in ids:
                self.routes.lines[line_id] = replace(self.routes.resolve(line_id), capture_enabled=False)
        self.sessions[session["recording_session_id"]] = session
        self.runtime.changed()
        return dict(session)

    def stop(self, owner: str | None = None) -> None:
        changed = False
        for session in self.sessions.values():
            if session["state"] not in ("recording", "starting", "stopping") or (owner is not None and session["control_session_id"] != owner):
                continue
            self.routes.capture(session["line_ids"], None, None)
            session["state"] = "stopped"
            changed = True
        if changed:
            self.runtime.changed()

    def stop_session(self, session_id):
        session = self.sessions.get(session_id)
        if session is not None and session["state"] in ("recording", "starting", "stopping"):
            self.routes.capture(session["line_ids"], None, None)
            session["state"] = "stopped"
            self.runtime.changed()

    def active(self) -> list[dict]:
        return [dict(item) for item in self.sessions.values() if item["state"] in ("recording", "starting", "stopping", "faulted")]

    def finish_start(self, session_id: str, success: bool):
        session = self.sessions[session_id]
        session["state"] = "recording" if success else "stopped"
        self.routes.capture(session["line_ids"], session["control_session_id"] if success else None,
                            session_id if success else None)
        self.runtime.changed()


def session_schema() -> dict:
    from ccwa.core.schema import object_schema
    return object_schema({"recording_session_id": {"type": "string"},
                          "control_session_id": {"type": "string"},
                          "line_ids": {"type": "array", "items": {"type": "string"}},
                          "state": {"enum": ["starting", "recording", "stopping", "stopped", "faulted"]},
                          "started_at": {"type": "string"}})
