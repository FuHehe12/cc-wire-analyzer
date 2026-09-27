"""Snapshot pagination freezes metadata and reconstructs exact Unicode text."""
import hashlib
from urllib.parse import urlsplit, parse_qs

import pytest

from ccwa.store.artifacts import ArtifactStore
from ccwa.store.prompt_snapshots import PromptSnapshots
from ccwa.query.snapshot_reads import SnapshotReads, register_snapshot_reads
from ccwa.query.registry import Registry
from ccwa.core.schema import validate_json
from ccwa.core.errors import AppError


def create(store, name, text):
    data = text.encode()
    return store.create(name=name, sections=[{"section_id": "0", "part_id": "p0", "field": "text", "kind": "text",
        "source_refs": [], "content_hash": hashlib.sha256(data).hexdigest(), "utf8_bytes": len(data), "unicode_chars": len(text)}],
        content=lambda section: iter([data]))


def test_snapshot_metadata_freezes_and_part_budget_is_lossless(tmp_path):
    artifacts = ArtifactStore(tmp_path).start()
    snapshots = PromptSnapshots(artifacts).start()
    service = SnapshotReads(snapshots).start()
    registry = Registry()
    register_snapshot_reads(registry, service.execute)
    first = create(snapshots, "A", "中🙂e\u0301"*1200)
    second = create(snapshots, "B", "small")
    page = service.read("snapshots.list", {"limit": 1})
    validate_json(dict(registry.get("snapshots.list").output_schema), page)
    assert page["coverage"]["selected"] == 2
    displayed = page["data"]["items"][0]["prompt_snapshot_id"]
    later = first if first["prompt_snapshot_id"] != displayed else second
    snapshots.update(later["prompt_snapshot_id"], expected_revision=1, name="edited", note="", tags=[])
    token = parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]
    tail = service.read("snapshots.list", {"cursor": token})
    assert tail["data"]["items"][0]["name"] != "edited"
    with pytest.raises(AppError) as error:
        service.read("snapshots.list", {"cursor": token, "q": "changed"})
    assert error.value.code == "cursor_mismatch"
    path = {"id": first["prompt_snapshot_id"], "part": "0"}
    args = {"max_bytes": 2048, "_context": {"path": path}}
    chunks, snapshot_ids = [], set()
    for _ in range(100):
        result = service.read("snapshots.part", args)
        validate_json(dict(registry.get("snapshots.part").output_schema), result)
        from ccwa.query.cursors import canonical
        assert len(canonical(result)) <= 2048
        chunks.append(result["data"]["text"])
        snapshot_ids.add(result["snapshot_id"])
        if not result["truncated"]:
            break
        args = {"cursor": parse_qs(urlsplit(result["next"]["page"]).query)["cursor"][0], "_context": {"path": path}}
    assert "".join(chunks) == "中🙂e\u0301"*1200
    assert len(snapshot_ids) == 1
