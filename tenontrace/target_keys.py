from .bounds import COLUMNS, TABLES
from .errors import require
from .names import name
from .shapes import array, boolean, object_fields, unique_names

PREDICATE_OPS = {"=", "<>", "!=", "<", "<=", ">", ">=", "is_null", "is_not_null"}
GENERATED_STRATEGIES = {"preserve", "materialize"}


def predicate_for(raw):
    object_fields(raw, ("all",))
    terms = []
    for term in array(raw["all"], 1, COLUMNS):
        object_fields(term, ("column", "op"), ("value",))
        operator = term["op"]
        require(operator in PREDICATE_OPS, "predicate_op", "谓词运算符不在支持集合内。", op=operator)
        entry = {"column": name(term["column"]), "op": operator}
        if operator in {"is_null", "is_not_null"}:
            require("value" not in term, "predicate_value", "空值谓词不接受字面值。")
        else:
            require("value" in term and type(term["value"]) in {str, int, float},
                    "predicate_value", "比较谓词需要字符串或数值字面值。")
            entry["value"] = term["value"]
        terms.append(entry)
    return {"all": terms}


def keys_for(table, columns):
    primary = unique_names(table["key"], 1, COLUMNS)
    indexes = []
    for index in array(table.get("indexes", []), 0, COLUMNS):
        object_fields(index, ("name", "columns"), ("unique", "where"))
        entry = {"name": name(index["name"]), "columns": unique_names(index["columns"], 1, COLUMNS),
                 "unique": boolean(index.get("unique", False))}
        if "where" in index:
            require(index["where"] is not None, "predicate_shape", "部分索引需要非空谓词。")
            entry["where"] = predicate_for(index["where"])
        indexes.append(entry)
    foreign = []
    for ref in array(table.get("foreign", []), 0, TABLES):
        object_fields(ref, ("columns", "table", "references"))
        local = unique_names(ref["columns"], 1, COLUMNS)
        remote = unique_names(ref["references"], 1, COLUMNS)
        require(len(local) == len(remote), "reference_arity", "外键两侧列数不同。")
        foreign.append({"columns": local, "table": name(ref["table"]), "references": remote})
    for keyset in [primary] + [index["columns"] for index in indexes] + [ref["columns"] for ref in foreign]:
        require(set(keyset) <= columns, "target_column", "键定义引用不存在的目标列。")
    for index in indexes:
        if "where" in index:
            unknown = {term["column"] for term in index["where"]["all"]} - columns
            require(not unknown, "predicate_column", "谓词引用不存在的目标列。", columns=sorted(unknown))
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
            full_unique = [parent["key"]] + [i["columns"] for i in parent["indexes"]
                                            if i["unique"] and "where" not in i]
            require(ref["references"] in full_unique, "parent_key",
                    "外键引用需要按同顺序声明的完整唯一键，部分唯一索引不能作为父键。", table=ref["table"])
