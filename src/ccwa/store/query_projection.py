# feature_ids: APP-04, PRO-05, TOOL-07
"""Read bounded protocol metadata without materializing accumulated message parts."""
import json

from ccwa.core.errors import AppError


def protocol_summary(store, day, identity, root):
    store.validate_ref(day, root)
    with store._read_connection(day) as connection:
        row = connection.execute("""SELECT json_remove(payload_json,
            '$.normalized.parts','$.normalized.request.containers','$.normalized.response.candidates') AS compact,
            (SELECT json_group_array(json_extract(value,'$.payload.name'))
             FROM json_each(payload_json,'$.normalized.parts') WHERE json_extract(value,'$.kind')='tool_call') AS tools,
            (SELECT json_group_object(reason,amount) FROM (
              SELECT CASE WHEN json_extract(value,'$.kind')='media' THEN 'media'
                ELSE json_extract(value,'$.payload.visibility') END AS reason,count(*) AS amount
              FROM json_each(payload_json,'$.normalized.parts')
              WHERE reason IN ('media','encrypted','redacted','signature') GROUP BY reason)) AS exclusions
            FROM entities WHERE generation_id=? AND kind='protocol' AND entity_id=?
            AND valid_from_revision<=? AND (valid_to_revision IS NULL OR valid_to_revision>?)""",
            (root['generation_id'], identity, root['cache_revision'], root['cache_revision'])).fetchone()
    if row is None:
        raise AppError("not_found")
    parsed = json.loads(row["compact"])["normalized"]
    parsed["parts"] = [{"kind": "tool_call", "payload": {"name": name}} for name in json.loads(row["tools"])]
    parsed["_search_excluded"] = json.loads(row["exclusions"])
    return parsed
