# feature_ids: REC-06, REC-08
"""Count annotations that will lose their last visible recording."""
from ccwa.core.ids import decode_step_id
from ccwa.store.artifacts import ArtifactStore
from ccwa.store.db import digest, opened


def _thread_notes(catalog, artifacts, selected, revisions):
    indexed = catalog.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='thread_members'").fetchone()
    incomplete = {}
    count = 0
    unknown = False
    for row in artifacts.execute("""SELECT source_id,thread_id,valid_from_revision FROM thread_annotations
            WHERE valid_to_revision IS NULL AND note<>''"""):
        source = row["source_id"]
        if source not in selected:
            continue
        days = {item[0] for item in catalog.execute("""SELECT DISTINCT day FROM thread_members
            WHERE source_id=? AND thread_id=? AND valid_to_catalog_revision IS NULL""",
            (source, row["thread_id"]))} if indexed else set()
        if days - selected[source]:
            continue
        if source not in incomplete:
            # Imported labels can arrive before their first timeline publication.
            incomplete[source] = not indexed or catalog.execute("""SELECT 1 FROM exchange_locations e
                WHERE e.source_id=? AND NOT EXISTS (SELECT 1 FROM thread_members m
                WHERE m.source_id=e.source_id AND m.exchange_id=e.exchange_id
                AND m.valid_to_catalog_revision IS NULL) LIMIT 1""", (source,)).fetchone() is not None
        if days or incomplete[source]:
            unknown |= incomplete[source]
            revisions.append(row["valid_from_revision"])
            count += 1
    return None if unknown else count


def deletion_impact(bundles, catalog, refs):
    selected = {}
    for ref in refs:
        selected.setdefault(str(ref.source_id), set()).add(ref.day.isoformat())
    revisions = []
    stars = step_notes = thread_notes = 0
    artifacts = bundles.artifacts or ArtifactStore(bundles.root)
    if selected and (bundles.artifacts is not None or artifacts.path.exists()):
        with opened(artifacts.path, readonly=True) as source:
            source.execute("BEGIN")
            for row in source.execute("""SELECT target_step_id,star,note<>'' AS has_note,valid_from_revision
                    FROM annotations WHERE valid_to_revision IS NULL AND (star OR note<>'')"""):
                key = decode_step_id(row["target_step_id"])
                source_id = str(key.source_id)
                if source_id not in selected:
                    continue
                day = catalog.execute("SELECT day FROM exchange_locations WHERE source_id=? AND exchange_id=?",
                                      (source_id, str(key.exchange_id))).fetchone()
                if day and day[0] in selected[source_id]:
                    stars += row["star"]
                    step_notes += row["has_note"]
                    revisions.append(row["valid_from_revision"])
            thread_notes = _thread_notes(catalog, source, selected, revisions)
    impact = {"stars": stars, "step_notes": step_notes, "thread_notes": thread_notes}
    # Match the selected dates and edits, including an edited note with the same counts.
    dates = {source: sorted(days) for source, days in selected.items()}
    return impact, digest([dates, sorted(revisions), impact]).hex()
