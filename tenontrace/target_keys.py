from .bounds import COLUMNS, TABLES
from .errors import require
from .keysets import aligned, present, same_order, target_key
from .names import name
from .shapes import array, boolean, object_fields


def keys_for(table, columns):
    primary = target_key(table["key"], 1, COLUMNS)
    indexes = []
    for index in array(table.get("indexes", []), 0, COLUMNS):
        object_fields(index, ("name", "columns"), ("unique",))
        indexes.append({"name": name(index["name"]), "columns": target_key(index["columns"], 1, COLUMNS),
                        "unique": boolean(index.get("unique", False))})
    foreign = []
    for ref in array(table.get("foreign", []), 0, TABLES):
        object_fields(ref, ("columns", "table", "references"))
        local = target_key(ref["columns"], 1, COLUMNS)
        remote = target_key(ref["references"], 1, COLUMNS)
        aligned(local, remote)
        foreign.append({"columns": local, "table": name(ref["table"]), "references": remote})
    for keyset in [primary] + [index["columns"] for index in indexes] + [ref["columns"] for ref in foreign]:
        present(keyset, columns)
    return primary, indexes, foreign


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
            require(same_order(ref["references"], keys), "parent_key", "外键引用需要按同顺序声明唯一键。",
                    table=ref["table"])
