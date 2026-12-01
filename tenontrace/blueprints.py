from .bounds import COLUMNS, TABLES
from .ddl import parse_check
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
        object_fields(raw_field, ("name", "kind", "from"), ("required", "check"))
        fields.append({"name": name(raw_field["name"]), "kind": choice(raw_field["kind"], KINDS),
                       "required": boolean(raw_field.get("required", False)),
                       "from": mapping_for(raw_field["from"], available)})
    columns = {f["name"] for f in fields}
    require(len(columns) == len(fields), "target_duplicate_column", "目标列名称重复。", table=target)
    for raw_field, field in zip(raw["columns"], fields):
        if "check" in raw_field:
            field["check"] = parse_check(raw_field["check"])
    key, indexes, foreign = keys_for(raw, columns)
    for f in fields:
        if "literal" in f["from"]:
            projected(f, {}, key=f["name"] in key)
        require(not ("generated" in f["from"] and f["name"] in key), "target_generated",
                "生成列不能作为目标主键。", table=target, column=f["name"])
    return {"name": target, "source": source, "columns": fields, "key": key,
            "indexes": indexes, "foreign": foreign}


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
    return store.add_blueprint(plan, changes(by_name, plan))
