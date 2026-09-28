"""M-02/Q-09: 300 step change rows fit a single 32 KiB response."""
from ccwa.query.cursors import canonical
from ccwa.core.scope import PageRequest
from test_timeline_store import system, record, publish, read


def test_three_hundred_change_rows_fit_without_repeating_step_id_per_field(system):
    record(system)
    publish(system)
    service = system[3]
    context, scope, page, extras, path, position = service.context("steps.list",
        {"client_session_id":"s", "fields":"changes", "limit":300, "max_bytes":32768})
    entries, stats = service.collect(context, scope, extras)
    prototype = entries[0]
    rows = []
    for i in range(300):
        sid = f"st_{i:043d}"
        prior = f"st_{i-1:043d}" if i else None
        changes = prototype['timeline']['changes'] | {"step_id":sid, "compared_step_id":prior,
            "system_change":"same" if i else "unknown", "tools_change":"same" if i else "unknown",
            "parameter_changes":{"state":"same" if i else "unknown", "changed_names":[], "compared_step_id":prior}}
        rows.append(prototype | {"row":prototype['row'] | {"step_id":sid}, "timeline":prototype['timeline'] | {"changes":changes}})
    items, project = service.prepare("steps.list", context, scope, extras, path, rows, stats)
    value = service.page("steps.list", context, scope, page, extras, path, 0, items, project, stats)
    assert value['next']['page'] is None
    assert len(canonical(value)) < 32768
    table = value['data']
    assert len(table['rows']) == 300
    columns = table['columns']
    first, last = table['rows'][0], table['rows'][-1]
    identities = table['dictionaries']['step_ids']
    assert identities[last[columns.index('step_id')]] == 'st_'+f'{299:043d}'
    assert identities[last[columns.index('compared_step_id')]] == 'st_'+f'{298:043d}'
    assert first[columns.index('compared_step_id')] is None


def test_page_uses_available_budget_instead_of_halving_to_half_empty(system):
    record(system)
    publish(system)
    service = system[3]
    context, scope, _, extras, path, _ = service.context("sessions.list", {"client_session_id":"s"})
    entries, stats = service.collect(context, scope, extras)
    values = [str(i)+"x"*1000 for i in range(50)]
    page = service.page("sessions.list", context, scope, PageRequest(limit=50, max_bytes=20000),
        extras, path, 0, values, lambda selected:{"items":selected}, stats)
    assert 19000 <= len(canonical(page)) <= 20000
