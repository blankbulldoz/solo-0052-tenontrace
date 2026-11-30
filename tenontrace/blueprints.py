from .bounds import COLUMNS, TABLES
from .errors import require
from .impact import changes
from .names import label, name
from .projection import KINDS, mapping_for, projected
from .shapes import array, boolean, choice, object_fields, unique_names
from .target_keys import GENERATED_STRATEGIES, check_target_graph, keys_for


def normalize_sql(text):
    return " ".join(text.split())


def generated_for(raw_field, field_name, key_columns, source_column):
    if "generated" not in raw_field:
        return None
    require(source_column is not None, "generated_source", "生成列只能来自源生成列。", column=field_name)
    directive = raw_field["generated"]
    object_fields(directive, ("strategy",), ("mode", "expression"))
    strategy = choice(directive["strategy"], GENERATED_STRATEGIES)
    require(field_name not in key_columns, "generated_key", "目标主键不接受生成列。", column=field_name)
    if strategy == "materialize":
        return {"strategy": "materialize"}
    mode = choice(directive.get("mode", "virtual"), {"virtual", "stored"})
    expression = directive.get("expression")
    require(isinstance(expression, str) and expression.strip(), "generated_expression",
            "保留生成列需要非空表达式。", column=field_name)
    return {"strategy": "preserve", "mode": mode, "expression": expression.strip()}


def target_for(raw, sources):
    object_fields(raw, ("name", "source", "columns", "key"), ("indexes", "foreign"))
    target, source = name(raw["name"]), name(raw["source"])
    require(source in sources, "source_table", "目标引用不存在的来源表。", table=source)
    origin = sources[source]
    source_columns = {c["name"]: c for c in origin["columns"]}
    available = set(source_columns)
    key_columns = set(unique_names(raw["key"], 1, COLUMNS))
    fields = []
    for raw_field in array(raw["columns"], 1, COLUMNS):
        object_fields(raw_field, ("name", "kind", "from"), ("required", "generated"))
        field_name = name(raw_field["name"])
        mapping = mapping_for(raw_field["from"], available)
        directive = generated_for(raw_field, field_name, key_columns,
                                  mapping.get("column") if "column" in mapping else None)
        if directive is not None:
            source_generated = source_columns[mapping["column"]].get("generated")
            require(source_generated is not None, "generated_source",
                    "只有源生成列可以声明生成策略。", column=field_name)
            if directive["strategy"] == "preserve":
                require(normalize_sql(directive["expression"]) == normalize_sql(source_generated["expression"]),
                        "generated_expression", "保留的表达式必须与来源生成列一致。", column=field_name)
                require(directive["mode"] == source_generated["mode"],
                        "generated_mode", "保留生成列的存储模式必须与来源一致。", column=field_name)
        fields.append({"name": field_name, "kind": choice(raw_field["kind"], KINDS),
                       "required": boolean(raw_field.get("required", False)),
                       "from": mapping, **({"generated": directive} if directive else {})})
    columns = {f["name"] for f in fields}
    require(len(columns) == len(fields), "target_duplicate_column", "目标列名称重复。", table=target)
    key, indexes, foreign = keys_for(raw, columns)
    for f in fields:
        if "literal" in f["from"]:
            projected(f, {}, key=f["name"] in key)
    return {"name": target, "source": source, "columns": fields, "key": key,
            "indexes": indexes, "foreign": foreign}


def accepted_waivings(payload):
    if "accept_waivings" not in payload:
        return []
    codes = array(payload["accept_waivings"], 0, TABLES * COLUMNS)
    normalized = []
    for code in codes:
        require(isinstance(code, str) and 0 < len(code) <= 80, "waiving_code", "放弃保证编码须为短字符串。")
        normalized.append(code)
    require(len(set(normalized)) == len(normalized), "waiving_duplicate", "放弃保证编码不能重复。")
    return normalized


def prepare(store, payload):
    object_fields(payload, ("source", "title", "targets"), ("omit", "accept_waivings"))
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
    plan = {"source": source["digest"], "title": label(payload["title"]), "targets": targets, "omit": omitted,
            "accept_waivings": accepted_waivings(payload)}
    return store.add_blueprint(plan, changes(by_name, plan))
