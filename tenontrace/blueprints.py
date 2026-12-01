from .bounds import COLUMNS, TABLES
from .errors import require
from .impact import changes
from .merging import merge_for
from .names import label, name
from .projection import KINDS, mapping_for, projected
from .shapes import array, boolean, choice, object_fields, unique_names
from .target_keys import check_target_graph, keys_for


def target_for(raw, sources):
    object_fields(raw, ("name", "source", "columns", "key"),
                  ("indexes", "foreign", "merge", "key_map", "value_map"))
    target, source = name(raw["name"]), name(raw["source"])
    require(source in sources, "source_table", "目标引用不存在的来源表。", table=source)
    source = sources[source]
    available = {c["name"] for c in source["columns"]}
    fields = []
    for raw_field in array(raw["columns"], 1, COLUMNS):
        object_fields(raw_field, ("name", "kind", "from"), ("required",))
        fields.append({"name": name(raw_field["name"]), "kind": choice(raw_field["kind"], KINDS),
                       "required": boolean(raw_field.get("required", False)),
                       "from": merge_field_for(raw_field, available) if raw.get("merge")
                       else mapping_for(raw_field["from"], available)})
    columns = {f["name"] for f in fields}
    require(len(columns) == len(fields), "target_duplicate_column", "目标列名称重复。", table=target)
    key, indexes, foreign = keys_for(raw, columns)
    merge = merge_for(raw["merge"], available) if raw.get("merge") else None
    key_map = key_map_for(raw.get("key_map"), source, fields, key) if raw.get("key_map") else None
    value_map = value_map_for(raw.get("value_map"), source, fields, key) if raw.get("value_map") else None
    require(merge is None or (key_map is None and value_map is None),
            "merge_key", "合并投影与逐行换键或改值不能同时声明。")
    if merge is not None:
        check_merge(merge, fields, key)
    for f in fields:
        if "literal" in f["from"] and f["name"] not in (key_map or {}):
            projected(f, {}, key=f["name"] in key)
    result = {"name": target, "source": source["name"], "columns": fields, "key": key,
              "indexes": indexes, "foreign": foreign}
    if merge is not None:
        result["merge"] = merge
    if key_map is not None:
        result["key_map"] = key_map
    if value_map is not None:
        result["value_map"] = value_map
    return result


def value_map_for(raw, source, fields, key):
    """显式逐行改值：非键目标列 -> 来源主键字面值到新值的覆盖。"""
    from .wire import scalar
    require(isinstance(raw, dict) and raw, "value_map", "改值映射至少覆盖一个目标列。")
    field_kinds = {f["name"]: f["kind"] for f in fields}
    result = {}
    for target_name, mapping in raw.items():
        require(target_name not in key, "value_map", "改值映射不能作用于目标主键列。", column=target_name)
        require(target_name in field_kinds, "value_map", "改值映射引用不存在的目标列。", column=target_name)
        require(isinstance(mapping, dict) and mapping, "value_map", "改值映射需要来源主键到新值的对照。")
        normalized = {}
        for old, new in mapping.items():
            require(new is None or type(new) is KINDS[field_kinds[target_name]],
                    "value_map", "改值新值与目标列存储类型不符。", column=target_name)
            if new is not None:
                scalar(new)
            normalized[old] = new
        result[target_name] = {"source_key": source["primary_key"][0] if len(source["primary_key"]) == 1
                               else None, "values": normalized}
        require(result[target_name]["source_key"] is not None, "value_map",
                "逐行改值仅支持单列来源主键的表。")
    return result


def key_map_for(raw, source, fields, key):
    """显式一对一换键：目标主键列 -> 来源主键列的字面值映射。"""
    from .wire import scalar
    require(isinstance(raw, dict) and len(raw) == len(key), "key_map", "换键映射须覆盖全部目标主键列。")
    source_keys = set(source["primary_key"])
    field_kinds = {f["name"]: f["kind"] for f in fields}
    result = {}
    for target_name, mapping in raw.items():
        require(target_name in key, "key_map", "换键映射只能作用于目标主键列。", column=target_name)
        require(isinstance(mapping, dict) and mapping, "key_map", "换键映射需要来源值到新值的对照。")
        source_column = next((f["from"].get("column") for f in fields
                              if f["name"] == target_name and "column" in f["from"]), None)
        require(source_column in source_keys, "key_map", "换键列必须直接投影自来源主键。", column=target_name)
        normalized = {}
        for old, new in mapping.items():
            require(type(new) is KINDS[field_kinds[target_name]] and new is not None,
                    "key_map", "换键新值与目标列存储类型不符。", column=target_name)
            scalar(new)
            normalized[old] = new
        require(len(normalized) == len(mapping), "key_map", "换键映射的来源值重复。")
        result[target_name] = {"source_column": source_column, "values": normalized}
    return result


def merge_field_for(raw_field, available):
    object_fields(raw_field["from"], ("column",), ("cast",))
    column = name(raw_field["from"]["column"])
    require(column in available, "source_column", "投影引用不存在的源列。", column=column)
    return {"column": column, "cast": raw_field["from"].get("cast", "keep")}


def check_merge(merge, fields, key):
    names = {g["column"] for g in merge["groups"]} | {a["name"] for a in merge["aggregates"]}
    require(names == {f["name"] for f in fields}, "merge_column",
            "合并表的列必须恰好由分组列与聚合列组成。")
    require(set(key) <= {g["column"] for g in merge["groups"]}, "merge_key",
            "合并表主键只能取自分组列。")
    require(all(f["required"] for f in fields if f["name"] in key), "merge_key", "合并表主键必须声明必填。")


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
