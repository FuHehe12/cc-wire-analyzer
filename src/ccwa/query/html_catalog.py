# feature_ids: APP-05, APP-04, NFR-08
"""Render the injected Registry catalog without executing operations."""
from html import escape

from ccwa.core.schema import dumps, json_value
from ccwa.query.html_shell import anchor, label, shell
from ccwa.query.html_views import View, MAX_HTML_BYTES, too_large


def catalog(specs, examples, context):
    sections = ["<p class=notice>"+label("sample_note", context.lang)+"</p>",
        '<label class="finder">'+label("find", context.lang)+'<input id="find-operation" type="search" autocomplete="off"></label>',
        '<nav class="contents">'+''.join('<a href="#op-'+escape(spec.operation_id, quote=True)+'">'+escape(spec.operation_id)+'</a>' for spec in specs)+'</nav>']
    for spec in specs:
        example = examples.get(spec.operation_id, {})
        readable = spec.method == "GET" and spec.audience == "shared"
        status = "restricted" if spec.audience == "ui" else "mutation" if spec.method != "GET" else example.get("kind", "reference")
        sections.append('<section class="operation" id="op-'+escape(spec.operation_id, quote=True)+'" data-search="'+escape(spec.operation_id+' '+spec.path+' '+spec.summary, quote=True)+'"><div class="op-head"><span class="method">'+escape(spec.method)
            +'</span><h2>'+escape(spec.operation_id)+'</h2><span class="badge">'+label(status, context.lang)+'</span></div>'
            '<p>'+escape(spec.summary)+'</p><p class="route">'+escape(example.get("url") or spec.path)+'</p>')
        if readable and example.get("url"):
            sections.append(anchor(example["url"], '<span class="open">'+label("read_example", context.lang)+'</span>', context))
        properties = json_value(spec.params_schema).get("properties", {})
        if properties:
            required = set(spec.params_schema.get("required", ()))
            rows = [{"name": name, "required": name in required, "schema": schema} for name, schema in properties.items()]
            sections.append('<details><summary>'+label("parameters", context.lang)+'</summary>'+View(context).value(rows)+'</details>')
        if not example.get("url"):
            from ccwa.query.examples import operation_example
            sections.append('<details><summary>'+label("reference", context.lang)+'</summary><pre>'+escape(dumps(operation_example(spec), pretty=True))+'</pre></details>')
        sections.append('<details><summary>'+label("schema", context.lang)+'</summary><pre>'+escape(dumps({
            "feature_ids": list(spec.feature_ids), "question_ids": list(spec.question_ids),
            "params_schema": json_value(spec.params_schema), "input_schema": json_value(spec.input_schema),
            "output_schema": json_value(spec.output_schema)}, pretty=True))+'</pre></details></section>')
    result = shell(''.join(sections), context)
    actual = len(result.encode("utf-8"))
    return result if actual <= MAX_HTML_BYTES else too_large(actual, context, maximum=MAX_HTML_BYTES, reason="rendered_bytes")
