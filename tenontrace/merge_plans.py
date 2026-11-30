"""双厂合并计划的形状校验与冻结。

计划同时绑定两个来源（保留各自 SHA-256 身份与顺序角色），目标表用
(mill, cell, slot) 或 (piece_id, mill) 承载合并主键，跨厂引用通过 references
段声明解析规则；无法自动判定的旧引用进入裁决清单。
"""
from .bounds import COLUMNS, TABLES
from .errors import require
from .names import name
from .projection import KINDS
from .shapes import array, choice, object_fields
from .target_keys import check_target_graph, keys_for


def _target(raw, sources_by_name):
    object_fields(raw, ("name", "key", "columns"), ("indexes", "foreign", "sources"))
    target = name(raw["name"])
    source_names = array(raw.get("sources", []), 1, TABLES)
    for entry in source_names:
        object_fields(entry, ("cartridge", "table"))
        digest = entry["cartridge"]
        require(digest in sources_by_name, "merge_source", "合并计划引用未登记的来源。", digest=digest)
        table = name(entry["table"])
        catalog = sources_by_name[digest]["catalog"]["tables"]
        require(any(item["name"] == table for item in catalog),
                "source_table", "来源不存在该表。", table=table)
    available = {column for digest in sources_by_name for item in sources_by_name[digest]["catalog"]["tables"]
                 for column in {c["name"] for c in item["columns"]}}
    fields = []
    for raw_field in array(raw["columns"], 1, COLUMNS):
        object_fields(raw_field, ("name", "kind", "from"), ("required",))
        rule = raw_field["from"]
        require(isinstance(rule, dict), "projection", "每个目标列需要一个投影对象。")
        if "literal" in rule:
            object_fields(rule, ("literal",))
            require(type(rule["literal"]) in {type(None), str, int, float},
                    "literal", "字面值仅支持字符串、数值和空值。")
            mapping = rule
        else:
            object_fields(rule, ("column",), ("cast",))
            column = name(rule["column"])
            require(column in available, "source_column", "投影引用不存在的源列。", column=column)
            mapping = {"column": column, "cast": rule.get("cast", "keep")}
        fields.append({"name": name(raw_field["name"]), "kind": choice(raw_field["kind"], KINDS),
                       "required": bool(raw_field.get("required", False)), "from": mapping})
    columns = {f["name"] for f in fields}
    require(len(columns) == len(fields), "target_duplicate_column", "目标列名称重复。", table=target)
    key, indexes, foreign = keys_for(raw, columns)
    return {"name": target, "sources": source_names, "columns": fields,
            "key": key, "indexes": indexes, "foreign": foreign}


def _reference(raw, target_names):
    object_fields(raw, ("table", "columns", "target", "references"), ("legacy",))
    table, target = name(raw["table"]), name(raw["target"])
    require(table in target_names and target in target_names,
            "reference_table", "引用解析声明指向不存在的目标表。")
    columns = array(raw["columns"], 1, COLUMNS)
    references = array(raw["references"], 1, COLUMNS)
    require(len(columns) == len(references), "reference_arity", "引用两侧列数不同。")
    legacy = raw.get("legacy", {})
    if legacy:
        object_fields(legacy, ("when", "then"), ("keep",))
        require(legacy["when"] in {"null_mill"}, "reference_rule", "不支持的旧引用判定条件。")
        require(legacy["then"] in {"adjudicate", "literal_mill", "drop"},
                "reference_rule", "不支持的旧引用处理动作。")
    return {"table": table, "columns": [name(c) for c in columns], "target": target,
            "references": [name(c) for c in references], "legacy": legacy}


def prepare_merge(store, payload):
    object_fields(payload, ("sources", "title", "targets"), ("references",))
    source_entries = array(payload["sources"], 2, 2)
    roles = []
    sources_by_name = {}
    for entry in source_entries:
        object_fields(entry, ("cartridge", "role"))
        digest = entry["cartridge"]
        role = name(entry["role"])
        require(role in {"alpha", "beta"}, "merge_role", "双厂来源角色只能是 alpha 或 beta。")
        cartridge = store.cartridge(digest)
        roles.append({"cartridge": digest, "role": role, "title": cartridge["title"]})
        sources_by_name[digest] = cartridge
    require({r["role"] for r in roles} == {"alpha", "beta"},
            "merge_role", "合并计划需要 alpha 与 beta 两个来源角色。")
    targets = [_target(raw, sources_by_name) for raw in array(payload["targets"], 1, TABLES)]
    require(len({t["name"] for t in targets}) == len(targets),
            "target_duplicate", "目标表名须唯一。")
    target_names = {t["name"] for t in targets}
    references = [_reference(raw, target_names) for raw in array(payload.get("references", []), 0, TABLES)]
    check_target_graph(targets)
    plan = {
        "kind": "dual_mill_merge",
        "title": payload["title"],
        "sources": roles,
        "targets": targets,
        "references": references,
    }
    return plan
