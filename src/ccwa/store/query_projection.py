# feature_ids: APP-04, PRO-05, TOOL-07
"""Read bounded protocol metadata without materializing accumulated message parts."""
import json

from ccwa.core.errors import AppError
from ccwa.store import entity_codec


def protocol_summary(store, day, identity, root):
    return compact_entity(store, day, "protocol", identity, root, entity_codec.protocol_summary)


def timeline_summary(store, day, identity, root):
    return compact_entity(store, day, "timeline", identity, root, entity_codec.timeline_summary)


def compact_entity(store, day, kind, identity, root, projection):
    store.validate_ref(day, root)
    with store._read_connection(day) as connection:
        if entity_codec.schema(connection) == 2:
            row = connection.execute("""SELECT compact_json FROM entities
                WHERE generation_id=? AND kind=? AND entity_id=?
                AND valid_from_revision<=? AND (valid_to_revision IS NULL OR valid_to_revision>?)""",
                (root['generation_id'], kind, identity, root['cache_revision'], root['cache_revision'])).fetchone()
            if row is None:
                raise AppError("not_found")
            if row[0] is not None:
                return json.loads(row[0])
    # Explicit compatibility for immutable version-1 cache rows. New revisions
    # publish compact metadata atomically with their full compressed entity.
    return projection(store.read_entity(day, kind, identity, root))
