"""Build the CLI contracts once per invocation without sharing mutable state."""
import json

from ccwa import entry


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
