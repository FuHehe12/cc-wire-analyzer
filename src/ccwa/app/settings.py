# feature_ids: APP-02, TOOL-02, CON-01, NFR-05, NFR-07
"""Revisioned settings; a private atomic file, explicit secret actions, no auto-start side effect."""
import asyncio
import copy
import threading
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ccwa.app.files import read_json, write_json
from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.scope import parse_timestamp
from ccwa.core.schema import validate_json
from ccwa.proxy.routes import parse_line
from ccwa.query.settings_contracts import settings_schema, COLUMNS

# Seven columns by default; the rest stay selectable in Settings (issue 261013_界面复查与重新设计).
DEFAULT_ORDER = ["annotation", "started_at", "status", "model", "duration", "usage", "preview",
                 "client", "kind", "changes", "upstream", "protocol", "provider"]
DEFAULT_VISIBLE = DEFAULT_ORDER[:7]


def defaults():
    return {"schema_version": 2, "revision": 0, "appearance": "system", "language": "zh", "scale": 100,
        "translation": {"target_language": "zh"},
        "display": {"density": "standard", "text_size": 16,
            "columns": {"requests": {"order": list(DEFAULT_ORDER), "visible": list(DEFAULT_VISIBLE), "widths": {}}},
            "layout": {"list_fraction": .42, "part_tree_width": 208}},
        "workspace": {"last_source": "local", "last_view": "requests", "ranges_by_source": {}},
        "recording": {"auto_start": False, "default_mode": "manual", "line_ids": []},
        "retention": {"retention_days": 30, "cache_days": 7}, "model_profiles": [], "client_profiles": []}


class Settings:
    def __init__(self, home, sid, changed, *, writer=write_json, retention_preview=None):
        self.path, self.sid, self.changed = home/"settings.json", sid, changed
        self.writer, self.retention_preview = writer, retention_preview
        self.lock = threading.RLock()
        self.value = None

    def start(self):
        with self.lock:
            self.value = read_json(self.path) or defaults()
            if self.value.get("schema_version") == 1:
                self.value["schema_version"] = 2
                self.value["translation"] = {"target_language": "zh"}
            # Preserve the existing column choices; expose the two previously
            # fixed columns when reading the earlier 0.5 settings shape.
            columns = self.value.get("display", {}).get("columns", {}).get("requests", {})
            old_order = columns.get("order", [])
            if len(old_order) == len(COLUMNS)-2 and set(old_order) == set(COLUMNS[:-2]):
                columns["order"] = old_order + list(COLUMNS[-2:])
                columns["visible"] = columns.get("visible", []) + list(COLUMNS[-2:])
            # Settings saved before 261013 kept the old default of all thirteen columns in contract
            # order; a user who never touched them gets the new seven-column default.
            if columns == {"order": list(COLUMNS), "visible": list(COLUMNS), "widths": {}}:
                columns.update(order=list(DEFAULT_ORDER), visible=list(DEFAULT_VISIBLE))
            self.validate(self.view())
        return self

    def view(self):
        with self.lock:
            result = copy.deepcopy(self.value)
            for profile in result["model_profiles"]:
                profile["configured"] = bool(profile.pop("secret", ""))
            return result

    @staticmethod
    def validate(value):
        try:
            validate_json(settings_schema(), value)
        except Exception as error:
            from jsonschema import ValidationError
            if not isinstance(error, ValidationError):
                raise
            raise bad_parameter("changes", "settings_schema") from None
        for profiles in (value["model_profiles"], value["client_profiles"]):
            if len({profile["profile_id"] for profile in profiles}) != len(profiles):
                raise bad_parameter("profile_id", "duplicate_profile")
        for profile in value["model_profiles"]:
            line = parse_line({"upstream_url": profile["base_url"], "provider_hint": "model"})
            if line.base_query_bytes:
                raise bad_parameter("base_url", "query_credentials_not_allowed")
        for profile in value["client_profiles"]:
            for address in profile["upstreams"].values():
                line = parse_line({"upstream_url": address, "provider_hint": "model"})
                if line.base_query_bytes:
                    raise bad_parameter("upstreams", "query_credentials_not_allowed")
        for scope in value["workspace"]["ranges_by_source"].values():
            if parse_timestamp(scope["until"], "until") <= parse_timestamp(scope["since"], "since"):
                raise bad_parameter("until", "must_be_after_since")
            try:
                ZoneInfo(scope["timezone"])
            except (ZoneInfoNotFoundError, ValueError):
                raise bad_parameter("timezone", "invalid_timezone") from None

    def save(self, expected_revision, changes, retention_preview_token=None):
        with self.lock:
            if expected_revision != self.value["revision"]:
                raise AppError("revision_conflict", details={"current": self.view()})
            try:
                validate_json(settings_schema(changes=True), changes)
            except Exception as error:
                from jsonschema import ValidationError
                if not isinstance(error, ValidationError):
                    raise
                raise bad_parameter("changes", "settings_schema") from None
            candidate = copy.deepcopy(self.value)
            candidate.update(copy.deepcopy(changes))
            existing = {item["profile_id"]: item for item in self.value["model_profiles"]}
            if "model_profiles" in changes:
                for profile in candidate["model_profiles"]:
                    action = profile.pop("secret_action")
                    provided = profile.pop("secret", None)
                    if action == "replace" and (not provided or any(char in provided for char in "\r\n\0")):
                        raise bad_parameter("secret", "nonempty_single_line_required")
                    if action != "replace" and provided is not None:
                        raise bad_parameter("secret", "requires_replace_action")
                    profile["secret"] = provided if action == "replace" else "" if action == "clear" else existing.get(profile["profile_id"], {}).get("secret", "")
            public = copy.deepcopy(candidate)
            for profile in public["model_profiles"]:
                profile["configured"] = bool(profile.pop("secret", ""))
            self.validate(public)
            old_days, new_days = self.value["retention"]["retention_days"], candidate["retention"]["retention_days"]
            if new_days and (old_days == 0 or new_days < old_days) and self.retention_preview:
                self.retention_preview(new_days, expected_revision, retention_preview_token)
            candidate["revision"] += 1
            self.writer(self.path, candidate, self.sid)
            self.value = candidate
            self.changed()
            return self.view()

    def model(self, profile_id):
        with self.lock:
            selected = next((item for item in self.value["model_profiles"] if item["profile_id"] == profile_id), None)
            if selected is None:
                raise AppError("not_found", details={"field": "profile_id"})
            return copy.deepcopy(selected), self.value["revision"]

    def test_model(self, profile_id, override):
        with self.lock:
            selected = next((item for item in self.value["model_profiles"] if item["profile_id"] == profile_id), None)
            profile = copy.deepcopy(selected or {"profile_id": profile_id, "name": "Draft", "chunk_chars": 4000,
                "concurrency": 1, "secret": ""})
            draft = copy.deepcopy(override)
            action, secret = draft.pop("secret_action", "keep"), draft.pop("secret", None)
            if action == "replace" and (not secret or any(char in secret for char in "\r\n\0")):
                raise bad_parameter("secret", "nonempty_single_line_required")
            if action != "replace" and secret is not None:
                raise bad_parameter("secret", "requires_replace_action")
            profile.update(draft)
            profile["secret"] = secret if action == "replace" else "" if action == "clear" else profile["secret"]
            public = self.view()
            safe = copy.deepcopy(profile)
            safe["configured"] = bool(safe.pop("secret"))
            public["model_profiles"] = [safe]
            self.validate(public)
            return profile, self.value["revision"]

    async def execute(self, operation, arguments):
        if operation == "ui.config.get":
            return self.view()
        body = arguments["_body"]
        return await asyncio.to_thread(self.save, body["expected_revision"], body["changes"], body.get("retention_preview_token"))
