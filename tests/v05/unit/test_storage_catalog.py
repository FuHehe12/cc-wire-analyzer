"""Directory entries use real catalog dates and freeze independently of later captures."""
from urllib.parse import parse_qs, urlsplit

from test_query_reads import system, record
from ccwa.core.schema import validate_json
from ccwa.query.storage_catalog import StorageCatalog, register_storage_catalog
from ccwa.query.registry import Registry


def test_directory_real_storage_and_frozen_cursor(system):
    raw, artifacts, *_ = system
    record(raw)
    service = StorageCatalog(raw.catalog, artifacts).start()
    registry = Registry()
    register_storage_catalog(registry, service.execute)
    first = service.read({"limit": 1})
    validate_json(dict(registry.get("ui.storage.catalog").output_schema), first)
    row = first["data"]["days"][0]
    assert row["day"] == raw.catalog.days()[0]["day"]
    assert row["steps"] == 1 and row["bytes"] > 0 and row["available"]
    assert first["data"]["sources"][0]["source_id"] == raw.catalog.source_id
    value = service.pages.get(first["snapshot_id"])
    link = service.response(value, value["metadata"]["options"], [], 0)["next"]["page"]
    record(raw)
    frozen = service.read({"cursor": parse_qs(urlsplit(link).query)["cursor"][0]})
    assert frozen["data"]["days"][0]["steps"] == 1
    assert service.read({})["data"]["days"][0]["steps"] == 2
