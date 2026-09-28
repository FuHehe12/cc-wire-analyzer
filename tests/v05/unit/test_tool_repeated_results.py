"""Small Q-06 content must not grow with repeated cumulative history."""
import json
from test_timeline_store import system, record, publish, read


def test_repeated_tool_result_detail_fits_small_budget_and_full_occurrences_continue(system):
    answer = {"id":"r", "type":"message", "role":"assistant", "model":"synthetic",
        "content":[{"type":"tool_use","id":"c","name":"Read","input":{"file_path":"one.txt"}}],
        "stop_reason":"tool_use", "usage":{"input_tokens":1,"output_tokens":1}}
    record(system,response=answer)
    history = {"model":"synthetic","max_tokens":20,"messages":[{"role":"user","content":"hello"},
        {"role":"assistant","content":answer["content"]},
        {"role":"user","content":[{"type":"tool_result","tool_use_id":"c","content":"unique answer"}]}]}
    for n in range(35):record(system,stamp=1780185600000000+n,request=history)
    history["messages"][-1]["content"][0]["content"] = "changed answer"
    record(system,stamp=1780185600000100,request=history)
    publish(system)
    # Discovery is separate from the Q-06 single-result read.
    calls=read(system,"tools.list",{"client_session_id":"s","max_bytes":8192})
    call=calls["data"]["items"][0]
    detail=read(system,"tools.get",{"max_bytes":8192},{"id":call["tool_call_id"]})
    assert json.loads(detail["data"]["input"]["text"]) == {"file_path":"one.txt"}
    assert len(detail["data"]["results"]) == 2
    assert {r["content"]["text"] for r in detail["data"]["results"]} == {"unique answer", "changed answer"}
    assert detail["data"]["call"]["visible_result_count"] == 36
    assert detail["data"]["call"]["result_occurrences_complete"] is False
    assert not detail["next"]["page"] and not detail["next"]["parts"]
    assert len(json.dumps(detail).encode()) < 8192
    all_results=read(system,"tools.get",{"max_bytes":8192,"occurrences":"all","limit":1},{"id":call["tool_call_id"]})
    assert len(all_results["data"]["results"]) == 1 and all_results["next"]["page"]
