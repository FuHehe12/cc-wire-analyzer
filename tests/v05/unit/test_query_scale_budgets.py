"""First-page question budgets against the real 535-record / 300-step fixture."""
import asyncio
import json
import time

from ccwa.query.analysis_service import AnalysisService
from ccwa.query.jobs import JobManager
from ccwa.query.reads import ReadService


def assert_question_budgets(system):
    jobs = JobManager(system[1])
    reads = ReadService(system[0], system[2], system[1], jobs=jobs)
    analysis = AnalysisService(reads, jobs).start()
    jobs.start()
    try:
        scope = {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"}
        cases = [("Q-11", "search.list", {"q": "fixture result 298"}, 16384),
                 ("Q-13", "errors.list", {}, 16384),
                 ("Q-03", "sessions.list", {}, 16384),
                 ("Q-17", "sessions.list", {"client_session_id": "scale-loop"}, 8192),
                 ("Q-07", "tools.list", {"client_session_id": "scale-loop", "group_by": "tool"}, 8192),
                 ("Q-08", "steps.list", {"client_session_id": "scale-loop", "fields": "timing"}, 32768),
                 ("Q-09", "steps.list", {"client_session_id": "scale-loop", "fields": "changes"}, 32768)]
        session = system[3].read("sessions.list", scope | {"client_session_id":"scale-loop"})["data"]["items"][0]["session_id"]
        cases.append(("Q-10", "sessions.timeline", {"_context":{"path":{"id":session}},"fields":"relations"},16384))
        call = system[3].read("sessions.get", {"_context":{"path":{"id":session}}})["data"]["turns"][0]["tool_call_ids"][0]
        cases.append(("Q-06", "tools.get", {"_context":{"path":{"id":call}}},8192))
        failures = []
        for question, operation, params, budget in cases:
            service = analysis if operation in ("search.list", "errors.list") else reads
            stamp = time.monotonic()
            page = asyncio.run(service.execute(operation, scope | params | {"max_bytes": budget}))
            size = len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode())
            pending = "job" in page["data"]
            row = {"question": question, "bytes": size, "seconds": round(time.monotonic()-stamp, 3), "pending": pending}
            print(json.dumps(row), flush=True)
            if pending or size > budget:
                failures.append(row)
            else:
                assert page["coverage"]["complete"]
                if question == "Q-06":
                    assert page["data"]["results"][0]["content"]["text"] == "fixture result 0"
                    assert len(page["data"]["results"]) == 1 and not page["next"]["page"]
                if question == "Q-10":
                    assert page["data"]["items"] == [] and not page["next"]["page"]
                if question == "Q-03":
                    assert len(page["data"]["items"]) == 20
                if question == "Q-17":
                    assert page["data"]["items"][0]["step_count"] == 300
                if question in {"Q-08", "Q-09"}:
                    assert not page["next"]["page"]
            assert jobs.wait_idle(180)
        assert not failures, failures
    finally:
        jobs.close()
