# feature_ids: APP-05, APP-04
"""Small observations from published reads; no scans, replay, or job submission."""
from ccwa.core.ids import DayRef, ExchangeKey
from ccwa.core.scope import Scope


def sample_observations(reads):
    locations = reads.raw.catalog.list_locations(limit=3)
    if not locations:
        return {"steps.list": {"data": {"items": []}}}
    days = sorted({DayRef(item["source_id"], item["day"]) for item in locations}, key=lambda day: (str(day.source_id), day.day))
    context = reads.derived.freeze(Scope(source="all", time_mode="all").to_dict(), "steps.list", "ingest_seq_desc", days)
    rows, sessions, sources, calls, visible = [], {}, {}, [], set()
    with reads.derived.read_session():
        for item in locations:
            record = reads.raw.project_at(ExchangeKey(item["source_id"], item["exchange_id"]), context)
            row, *_ = reads.project(record, context, compact=True)
            rows.append(row)
            sources[row["source_id"]] = {"source_id": row["source_id"]}
            if row["session_id"]:
                sessions[row["session_id"]] = {"session_id": row["session_id"]}
            timeline = reads.timeline.entity(record, context)
            if timeline:
                calls.extend(timeline["calls"])
                visible.update(result["occurrence_id"] for result in timeline["results"])
    # A result example must actually be part of the pinned sample's days.
    tools = [{"tool_call_id": call["tool_call_id"], "result_occurrences": [value for value in call["result_occurrences"] if value in visible]}
             for call in calls[:3]]
    return {operation: {"data": {"items": items}, "snapshot_id": context["snapshot_id"]}
            for operation, items in (("steps.list", rows), ("sessions.list", list(sessions.values())),
                                     ("sources.list", list(sources.values())), ("tools.list", tools))}
