# feature_ids: APP-03, APP-04, APP-05, NFR-07, NFR-08
"""Real registry paths, strict contracts and safe shared-format projections."""
from dataclasses import replace
import json
import shlex

import pytest
from jsonschema import Draft202012Validator, ValidationError

from ccwa.core.errors import AppError
from ccwa.core.schema import validate_json
from ccwa.query.registry import Registry, build_registry

pytestmark = pytest.mark.unit


@pytest.fixture
def registry():
    # A synthetic DTO schema isolates this test from the app's Runtime implementation.
    schema = {"type": "object", "additionalProperties": False,
              "required": ["state", "counter"],
              "properties": {"state": {"enum": ["serving"]},
                             "counter": {"type": "integer", "minimum": 0}}}
    return build_registry(lambda: {"state": "serving", "counter": 3}, runtime_schema=schema)


def test_only_implemented_operations_are_registered_and_routes_are_unique(registry):
    assert {s.operation_id for s in registry.specs()} == {"runtime.get", "guide.read"}
    assert registry.by_route("GET", "/api/runtime") is registry.get("runtime.get")
    for operation in ("steps.list", "recording.start", "ui.storage.delete"):
        with pytest.raises(AppError) as caught:
            registry.get(operation)
        assert caught.value.code == "unknown_operation"
    with pytest.raises(AppError):
        registry.by_route("POST", "/api/runtime")
    spec = registry.get("runtime.get")
    with pytest.raises(ValueError):
        registry.register(spec, lambda params: {})
    with pytest.raises(ValueError):
        registry.register(replace(spec, operation_id="other.read"), lambda params: {})


def test_help_and_metadata_never_invoke_handler_and_http_guide_has_same_data(registry):
    def forbidden():
        raise AssertionError("Metadata must not probe runtime")
    isolated = build_registry(forbidden, runtime_schema={"type": "object"})
    assert len(isolated.help()["operations"]) == 2
    assert registry.execute("guide.read") == registry.help()
    assert registry.execute("guide.read", [("topic", "runtime.get")]) == registry.help("runtime.get")
    assert len(registry.help("runtime.get")["actions"]) == 11
    assert set(registry.help("runtime.get")["actions"][0]["labels"]) == {"zh", "en", "ja"}
    assert "--param KEY=VALUE" in registry.help()["usage"]
    assert len(registry.help("contracts")["operations"]) == len(registry.specs())
    assert all("output_schema" in value for value in registry.help("contracts")["operations"])


@pytest.mark.parametrize("pairs", [
    [("source", "all")], [("format", "json"), ("format", "html")],
    [("format", "javascript")], [("format", True)], [("format", None)],
])
def test_runtime_rejects_unsupported_scope_duplicate_and_wrong_format(registry, pairs):
    with pytest.raises(AppError) as caught:
        registry.execute("runtime.get", pairs)
    assert caught.value.code == "bad_parameter"


def test_generated_contracts_validate_real_data_and_reject_bad_types(registry):
    document = registry.export_schema()
    Draft202012Validator.check_schema(document)
    assert len(document["x-ccwa-operations"]) == 2
    for metadata in document["x-ccwa-operations"]:
        result = registry.execute(metadata["operation_id"])
        validate_json({"$defs": document["$defs"], **metadata["result"]}, result)
    with pytest.raises(ValidationError):
        validate_json({"$defs": document["$defs"], "$ref": "#/$defs/RuntimeGetResult"},
                      {"state": "serving", "counter": True})
    jsdoc = registry.export_jsdoc()
    for name in document["$defs"]:
        assert "} " + name + " */" in jsdoc
    assert "RuntimeGetResult" in jsdoc
    assert registry.export_schema() == document


def test_schemas_are_defensively_frozen_and_export_mutation_cannot_change_validation():
    runtime_schema = {"type": "object", "required": ["ok"], "additionalProperties": False,
                      "properties": {"ok": {"type": "boolean"}}}
    registry = build_registry(lambda: {"ok": True}, runtime_schema=runtime_schema)
    runtime_schema["properties"]["ok"]["type"] = "string"
    spec = registry.get("runtime.get")
    with pytest.raises(TypeError):
        spec.output_schema["properties"]["ok"]["type"] = "integer"
    exported = registry.help("runtime.get")
    exported["operations"][0]["output_schema"]["properties"]["ok"]["type"] = "string"
    assert registry.execute("runtime.get") == {"ok": True}


def test_registry_reuses_only_valid_identical_schemas_and_checks_each_result(monkeypatch):
    from uuid import uuid4
    from jsonschema import SchemaError

    name = str(uuid4())
    seen, check = [], Draft202012Validator.check_schema

    def track(schema):
        if schema.get("title") == name:
            seen.append(schema["properties"]["text"]["minLength"])
        check(schema)

    monkeypatch.setattr(Draft202012Validator, "check_schema", staticmethod(track))
    schema = {"title": name, "type": "object", "required": ["text"],
              "properties": {"text": {"type": "string", "minLength": 1}}}
    first = build_registry(lambda: {"text": "a"}, runtime_schema=schema)
    second = build_registry(lambda: {"text": ""}, runtime_schema=json.loads(json.dumps(schema)))
    assert first.execute("runtime.get") == {"text": "a"}
    with pytest.raises(AppError) as error:
        second.execute("runtime.get")
    assert error.value.code == "internal"
    schema["properties"]["text"]["minLength"] = 2
    third = build_registry(lambda: {"text": "a"}, runtime_schema=schema)
    with pytest.raises(AppError) as error:
        third.execute("runtime.get")
    assert error.value.code == "internal"
    assert first.execute("runtime.get") == {"text": "a"}
    schema["properties"]["text"]["minLength"] = True
    for _ in range(2):
        with pytest.raises(SchemaError):
            build_registry(lambda: {}, runtime_schema=schema)
    assert seen == [1, 2, True, True]


def test_invalid_output_is_safe_internal_error_not_exception_dump():
    registry = build_registry(lambda: {"secret": "do-not-echo"}, runtime_schema={"type": "string"})
    with pytest.raises(AppError) as caught:
        registry.execute("runtime.get")
    assert caught.value.code == "internal"
    assert "do-not-echo" not in json.dumps(caught.value.to_dict("rq_test"))
    with pytest.raises(ValueError):
        build_registry(lambda: {})


def test_read_formats_preserve_same_data_and_escape_script_fence_payload(registry):
    payload = {"text": '</pre><script>alert("x")</script>\n```\n<img src=x>'}
    assert json.loads(registry.render(payload, "json")) == payload
    html = registry.render(payload, "html")
    assert "<script>" not in html and "<img" not in html
    assert "&lt;script&gt;" in html
    markdown = registry.render(payload, "markdown")
    assert all(line.startswith("    ") for line in markdown.splitlines())


def test_help_examples_use_actual_generic_cli_parameter_syntax(registry):
    for spec in registry.specs():
        operation = registry.help(spec.operation_id)["operations"][0]
        example = operation["examples"][0]
        argv = shlex.split(example["cli"])
        assert argv[:3] == ["python", "src/main.py", "query"]
        assert argv[3] == operation["operation_id"]
        assert argv[4] == "--param"
        name, value = argv[5].split("=", 1)
        assert registry.execute(operation["operation_id"], [(name, value)])


def test_registration_rejects_unsafe_or_unbounded_declarations(registry):
    original = registry.get("runtime.get")
    for changes in ({"path": "/api/../control"}, {"path": "/api/x?foo=bar"},
                    {"effect": "write"}, {"question_ids": ()}, {"byte_budget": True},
                    {"params_schema": {"type": "object"}}):
        with pytest.raises(ValueError):
            replace(original, **changes)
