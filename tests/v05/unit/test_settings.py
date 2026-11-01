"""Persistent preferences, explicit secret updates and failed-write atomicity."""
from uuid import uuid4

import pytest

from ccwa.app.settings import Settings
from ccwa.core.errors import AppError


def test_translation_language_is_persisted_independently_of_ui_and_v1_upgrades(tmp_path):
    import json
    from ccwa.app.settings import defaults
    value = defaults()
    value.pop("translation", None)
    value["schema_version"] = 1
    value["language"] = "ja"
    path = tmp_path/"settings.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    original = path.read_bytes()
    settings = Settings(tmp_path, None, lambda: None, writer=lambda p, v, _: p.write_text(json.dumps(v), encoding="utf-8")).start()
    assert settings.view()["schema_version"] == 2
    assert settings.view()["translation"] == {"target_language": "zh"}
    assert path.read_bytes() == original
    saved = settings.save(0, {"translation": {"target_language": "en"}})
    assert saved["language"] == "ja"
    assert Settings(tmp_path, None, lambda: None).start().view()["translation"] == {"target_language": "en"}


def test_unknown_settings_version_is_not_silently_migrated(tmp_path):
    import json
    from ccwa.app.settings import defaults
    value = defaults() | {"schema_version": 99}
    (tmp_path/"settings.json").write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(AppError):
        Settings(tmp_path, None, lambda: None).start()


def test_earlier_column_settings_preserve_choices_and_add_former_fixed_columns(tmp_path):
    import json
    from ccwa.app.settings import defaults
    from ccwa.query.settings_contracts import COLUMNS
    value = defaults()
    value["revision"] = 9
    columns = value["display"]["columns"]["requests"]
    columns.update(order=list(reversed(COLUMNS[:-2])), visible=["preview", "model"], widths={"preview": 320})
    path = tmp_path/"settings.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    original = path.read_bytes()
    settings = Settings(tmp_path, None, lambda: None).start()
    result = settings.view()
    assert result["revision"] == 9 and path.read_bytes() == original
    assert result["display"]["columns"]["requests"] == {
        "order": list(reversed(COLUMNS[:-2])) + ["upstream", "changes"],
        "visible": ["preview", "model", "upstream", "changes"], "widths": {"preview": 320}}



def test_untouched_old_default_columns_become_the_seven_column_default(tmp_path):
    import json
    from ccwa.app.settings import defaults, DEFAULT_ORDER, DEFAULT_VISIBLE
    from ccwa.query.settings_contracts import COLUMNS
    assert sorted(DEFAULT_ORDER) == sorted(COLUMNS) and DEFAULT_VISIBLE == DEFAULT_ORDER[:7]
    for columns, expected in (
            ({"order": list(COLUMNS), "visible": list(COLUMNS), "widths": {}},
             {"order": DEFAULT_ORDER, "visible": DEFAULT_VISIBLE, "widths": {}}),
            # Any user change keeps the saved choice as it is.
            ({"order": list(COLUMNS), "visible": list(COLUMNS[:5]), "widths": {}},
             {"order": list(COLUMNS), "visible": list(COLUMNS[:5]), "widths": {}})):
        value = defaults()
        value["display"]["columns"]["requests"] = columns
        path = tmp_path/"settings.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        assert Settings(tmp_path, None, lambda: None).start().view()["display"]["columns"]["requests"] == expected

def test_settings_secret_cas_reload_and_failure(tmp_path):
    def writer(path, value, sid):
        import json
        path.write_text(json.dumps(value), encoding="utf-8")
    settings = Settings(tmp_path, None, lambda: None, writer=writer).start()
    profile = {"profile_id": str(uuid4()), "name": "local test", "protocol": "messages",
        "model": "synthetic", "base_url": "http://127.0.0.1:19090", "chunk_chars": 1000,
        "concurrency": 1, "secret_action": "replace", "secret": "test-secret-value"}
    saved = settings.save(0, {"model_profiles": [profile], "scale": 125})
    assert saved["model_profiles"][0]["configured"] is True
    assert "test-secret-value" not in repr(saved)
    settings = Settings(tmp_path, None, lambda: None, writer=writer).start()
    assert settings.view() == saved
    with pytest.raises(AppError) as failure:
        settings.save(0, {"scale": 150})
    assert failure.value.code == "revision_conflict"
    keep = {**profile, "secret_action": "keep"}
    keep.pop("secret")
    settings.save(1, {"model_profiles": [keep]})
    assert settings.model(profile["profile_id"])[0]["secret"] == "test-secret-value"
    with pytest.raises(AppError):
        settings.save(2, {"model_profiles": [{**keep, "secret": "new"}]})
    before = settings.view()
    def broken(*args):
        raise OSError("synthetic disk full")
    settings.writer = broken
    with pytest.raises(OSError):
        settings.save(2, {"scale": 150})
    assert settings.view() == before
    settings.writer = writer
    saved = settings.save(2, {"model_profiles": [{**keep, "secret_action": "clear"}]})
    assert saved["model_profiles"][0]["configured"] is False


@pytest.mark.parametrize("changes", [
    {"scale": 95}, {"display": {"text_size": 12}}, {"recording": {"auto_start": True}},
    {"unexpected": True}, {"retention": {"retention_days": -1, "cache_days": 0}},
    {"workspace": {"last_source": "local", "last_view": "timeline", "ranges_by_source": {"local": {
        "since": "2026-09-27T00:00:00+08:00", "until": "2026-09-28T00:00:00+08:00", "timezone": "invalid-zone"}}}},
])
def test_settings_rejects_invalid_values_without_write(tmp_path, changes):
    def forbidden(*args):
        pytest.fail("Invalid settings must never write")
    settings = Settings(tmp_path, None, lambda: None, writer=forbidden).start()
    with pytest.raises(AppError):
        settings.save(0, changes)
    assert settings.view()["revision"] == 0


@pytest.mark.parametrize("address", ["https://user:secret@example.test", "https://example.test/?key=secret"])
def test_client_profiles_cannot_expose_url_credentials(tmp_path, address):
    def forbidden(*args):
        pytest.fail("Invalid client profile must not write")
    settings = Settings(tmp_path, None, lambda: None, writer=forbidden).start()
    profile = {"profile_id": str(uuid4()), "client": "claude", "executable_id": str(uuid4()),
        "cwd_token": str(uuid4()), "client_profile": None, "argv": [], "capture": True,
        "upstreams": {"anthropic": address}}
    with pytest.raises(AppError):
        settings.save(0, {"client_profiles": [profile]})
    assert settings.view()["revision"] == 0
