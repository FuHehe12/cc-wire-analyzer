"""Instructions are candidates from captured text, with exact duplicate counts."""
from ccwa.query.reads import ReadService
from ccwa.core.schema import validate_json, json_value
from ccwa.query.read_contracts import register_reads
from ccwa.query.registry import Registry
from test_analysis_queries import analysis, completed, pages, checked, cursor, request
from test_timeline_store import system, record, publish


def test_sources_are_grouped_with_all_occurrences_reachable(system, analysis):
    for _ in range(3):
        record(system, request=request("用户候选"*70, system="synthetic system instruction", tools=[{
            "name":"synthetic_tool", "description":"synthetic tool instruction", "input_schema":{"type":"object"}}]))
    record(system, request=request("short user input"))
    publish(system)
    first = completed(analysis, "instructions.list", {"limit":1,"max_bytes":10000})
    results = list(pages(analysis, "instructions.list", first))
    groups = [item for page in results for item in page["data"]["items"]]
    assert {group["kind"] for group in groups} == {"system", "user_candidate", "tool_description"}
    assert all(group["occurrences"] == 3 and group["step_count"] == 3 for group in groups)
    assert all(page["data"]["exhaustive"] is False and page["data"]["limitations"] for page in results)
    group = next(group for group in groups if group["kind"] == "system")
    occurrences = checked(analysis, "instructions.list", {"cursor":cursor(group["details_link"])})
    details = [item for page in pages(analysis, "instructions.list", occurrences) for item in page["data"]["items"]]
    assert len(details) == 3 and len({item["step_id"] for item in details}) == 3
    assert all(item["source_refs"] and item["read_link"] for item in details)
    assert first["coverage"]["selected"] == 4


def test_descriptor_preserves_parameter_and_hidden_reasoning_evidence(system):
    handle = record(system, request=request(model="synthetic", unknown_parameter={"future":True}), response={
        "type":"message", "role":"assistant", "content":[{"type":"redacted_thinking","data":"opaque"}],
        "stop_reason":"end_turn"})
    publish(system)
    reads = ReadService(system[0],system[2],system[1])
    response = reads.read("steps.get", {"_context":{"path":{"id":handle.step_id}}, "max_bytes":262144})
    registry = Registry()
    register_reads(registry, lambda *args: None)
    validate_json(json_value(registry.get("steps.get").output_schema), response)
    parts = response["data"]["parts"]
    model = next(part for part in parts if part["parameter_path"] == "/model")
    assert model["parameter_known"] and model["explanation_key"] == "parameter.model"
    unknown = next(part for part in parts if part["parameter_path"] == "/unknown_parameter")
    assert unknown["parameter_known"] is False and unknown["explanation_key"] is None
    hidden = next(part for part in parts if part["visibility"] == "redacted")
    assert hidden["preview"] is None and hidden["source_refs_total"] >= len(hidden["source_refs"])


def test_security_outline_exposes_only_submitted_evidence_with_readable_links(system):
    from urllib.parse import urlparse, parse_qs, unquote
    handle = record(system, request={"model":"synthetic", "system":"You are a security monitor. Rules.",
        "messages":[{"role":"user", "content":"synthetic submitted project context"},
                    {"role":"user", "content":'<transcript>\n{"Bash":"echo hello"}\n</transcript>'}]},
        response={"type":"message", "role":"assistant", "content":[{"type":"text",
            "text":"<block>yes<severity>80<reason>synthetic reason<category>test"}], "stop_reason":"end_turn"})
    publish(system)
    reads = ReadService(system[0], system[2], system[1])
    value = reads.read("steps.get", {"_context":{"path":{"id":handle.step_id}}})
    registry = Registry()
    register_reads(registry, lambda *args: None)
    validate_json(json_value(registry.get("steps.get").output_schema), value)
    special = value["data"]["special"]
    assert (special["action"], special["verdict"], special["severity"]) == ("Bash", "block", 80)
    assert {m["kind"] for m in special["sent_materials"]} == {"rules", "transcript", "submitted_context"}
    assert all(m["read_link"] for m in special["sent_materials"])
    target = urlparse(special["arguments"]["read_link"])
    arguments = {name: values[0] for name, values in parse_qs(target.query).items()}
    arguments["_context"] = {"path":{"id":handle.step_id, "part":unquote(target.path.rsplit("/",1)[1])}}
    assert reads.read("steps.part", arguments)["data"]["text"] == "echo hello"
