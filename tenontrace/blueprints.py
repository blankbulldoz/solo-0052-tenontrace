from .bounds import COLUMNS, TABLES
from .errors import require
from .impact import changes
from .names import label, name
from .projection import KINDS, mapping_for, projected
from .shapes import array, boolean, choice, object_fields, unique_names
from .target_keys import check_target_graph, keys_for


def target_for(raw, sources):
    object_fields(raw, ("name", "source", "columns", "key"), ("indexes", "foreign"))
    target, source = name(raw["name"]), name(raw["source"])
    require(source in sources, "source_table", "目标引用不存在的来源表。", table=source)
    available = {c["name"] for c in sources[source]["columns"]}
    fields = []
    for raw_field in array(raw["columns"], 1, COLUMNS):
        object_fields(raw_field, ("name", "kind", "from"), ("required",))
        fields.append({"name": name(raw_field["name"]), "kind": choice(raw_field["kind"], KINDS),
                       "required": boolean(raw_field.get("required", False)),
                       "from": mapping_for(raw_field["from"], available)})
    columns = {f["name"] for f in fields}
    require(len(columns) == len(fields), "target_duplicate_column", "目标列名称重复。", table=target)
    key, indexes, foreign = keys_for(raw, columns)
    for f in fields:
        if "literal" in f["from"]:
            projected(f, {}, key=f["name"] in key)
        elif "surrogate" in f["from"]:
            require(f["kind"] == "INTEGER", "surrogate_kind", "代理键列须声明为 INTEGER。", column=f["name"])
    return {"name": target, "source": source, "columns": fields, "key": key,
            "indexes": indexes, "foreign": foreign}


def bind_surrogates(targets, sources):
    bindings, refs = {}, []
    for target in targets:
        origin = sources[target["source"]]
        for field in target["columns"]:
            rule = field["from"]
            if "surrogate" not in rule:
                continue
            namespace = rule["surrogate"]
            if "columns" in rule:
                refs.append((origin, rule))
                continue
            require(namespace not in bindings, "surrogate_namespace", "代理键命名空间的属主声明重复。",
                    namespace=namespace)
            rule["columns"] = list(origin["primary_key"])
            bindings[namespace] = {"namespace": namespace, "source": target["source"],
                                   "key": list(origin["primary_key"])}
    for origin, rule in refs:
        binding = bindings.get(rule["surrogate"])
        require(binding is not None, "surrogate_namespace", "代理键引用缺少同计划内的属主表。",
                namespace=rule["surrogate"])
        matched = any(ref["parent"] == binding["source"] and ref["columns"] == rule["columns"]
                      and ref["references"] == binding["key"] for ref in origin["foreign_keys"])
        require(matched, "surrogate_reference", "代理键引用须沿来源已声明的外键指向属主主键。",
                namespace=rule["surrogate"], columns=rule["columns"])
    return [bindings[namespace] for namespace in sorted(bindings)]


def prepare(store, payload):
    object_fields(payload, ("source", "title", "targets"), ("omit",))
    source = store.cartridge(payload["source"])
    by_name = {item["name"]: item for item in source["catalog"]["tables"]}
    omitted = unique_names(payload.get("omit", []), 0, TABLES)
    targets = [target_for(raw, by_name) for raw in array(payload["targets"], 1, TABLES)]
    used = [t["source"] for t in targets]
    require(len(set(used)) == len(used) and len(set(t["name"] for t in targets)) == len(targets),
            "target_duplicate", "来源映射与目标表名须各自唯一。")
    require(not (set(used) & set(omitted)) and set(used + omitted) == set(by_name),
            "source_coverage", "每张源表须被投影一次或明确舍弃。", tables=sorted(by_name))
    check_target_graph(targets)
    plan = {"source": source["digest"], "title": label(payload["title"]), "targets": targets, "omit": omitted}
    bindings = bind_surrogates(targets, by_name)
    impact = changes(by_name, plan)
    if bindings:
        plan["surrogates"] = bindings
        impact["surrogates"] = store.bind_namespaces(bindings)
    return store.add_blueprint(plan, impact)
