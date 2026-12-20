"""Build the CLI contracts once per invocation without sharing mutable state."""
import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from ccwa import entry


def test_service_desktop_and_update_helper_do_not_build_unused_cli_contracts(tmp_path, monkeypatch):
    from ccwa.app import config, desktop, desktop_update

    fixture = config.Config(tmp_path, tmp_path / "discovery", None, None, None, ())
    monkeypatch.setattr(config, "load_config", lambda *args, **kwargs: fixture)
    monkeypatch.setattr(entry, "_serve", AsyncMock(return_value=11))
    monkeypatch.setattr(desktop, "run_desktop", lambda cfg: 12)
    monkeypatch.setattr(desktop_update, "run_helper", lambda cfg, ticket, pid, worker=False: 13 if worker else 14)
    registry = Mock(wraps=entry._registry)
    monkeypatch.setattr(entry, "_registry", registry)
    assert entry.main(["serve", "--started-by", "desktop"]) == 11
    assert entry._serve.await_args.args[0].mode == "desktop"
    assert entry.main([]) == 12
    helper = ["--ccwa-update-helper", str(uuid4()), "123"]
    assert entry.main(helper) == 14
    assert entry.main(helper + ["--worker"]) == 13
    registry.assert_not_called()


def test_query_and_invoke_reuse_their_own_parser_registry(monkeypatch, capsys):
    original = entry._registry
    calls = []

    def build():
        registry = original()
        calls.append(registry)
        return registry

    monkeypatch.setattr(entry, "_registry", build)
    # Neither invalid command may reach service discovery.
    monkeypatch.setattr("ccwa.app.config.load_config", lambda *args, **kwargs: object())
    for args in (["query", "steps.get"], ["invoke", "threads.annotate", "--json", "{}"]):
        assert entry.main(args) != 0
        error = json.loads(capsys.readouterr().err)["error"]
        assert error["code"] == "bad_parameter"
    assert len(calls) == 2
    assert calls[0] is not calls[1]
