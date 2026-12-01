from .bounds import COLUMNS, TABLES
from .errors import require
from .names import name
from .shapes import array, boolean, object_fields, unique_names


def keys_for(table, columns):
    primary = unique_names(table["key"], 1, COLUMNS)
    indexes = []
    for index in array(table.get("indexes", []), 0, COLUMNS):
        object_fields(index, ("name", "columns"), ("unique",))
        indexes.append({"name": name(index["name"]), "columns": unique_names(index["columns"], 1, COLUMNS),
                        "unique": boolean(index.get("unique", False))})
    foreign = []
    for ref in array(table.get("foreign", []), 0, TABLES):
        object_fields(ref, ("columns", "table", "references"))
        local = unique_names(ref["columns"], 1, COLUMNS)
        remote = unique_names(ref["references"], 1, COLUMNS)
        require(len(local) == len(remote), "reference_arity", "外键两侧列数不同。")
        foreign.append({"columns": local, "table": name(ref["table"]), "references": remote})
    for keyset in [primary] + [index["columns"] for index in indexes] + [ref["columns"] for ref in foreign]:
        require(set(keyset) <= columns, "target_column", "键定义引用不存在的目标列。")
    return primary, indexes, foreign


def collapse_for(table):
    return boolean(table.get("collapse", False))


def converge_for(table, columns):
    rules = []
    for rule in array(table.get("converge", []), 0, TABLES):
        object_fields(rule, ("columns", "to"))
        rules.append({"columns": unique_names(rule["columns"], 1, COLUMNS), "to": name(rule["to"])})
    for rule in rules:
        require(set(rule["columns"]) <= columns, "target_column",
                "收敛声明引用不存在的目标列。", table=rule["to"])
    return rules


def check_target_graph(targets):
    tables = {t["name"]: t for t in targets}
    namespace = set(tables)
    for table in targets:
        for index in table["indexes"]:
            require(index["name"] not in namespace, "index_name", "目标表与索引共享名称空间。", name=index["name"])
            namespace.add(index["name"])
        for ref in table["foreign"]:
            parent = tables.get(ref["table"])
            require(parent is not None, "parent_table", "外键引用不存在的目标表。", table=ref["table"])
            keys = [parent["key"]] + [i["columns"] for i in parent["indexes"] if i["unique"]]
            require(ref["references"] in keys, "parent_key", "外键引用需要按同顺序声明唯一键。", table=ref["table"])
