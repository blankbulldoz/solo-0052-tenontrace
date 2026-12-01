from .bounds import COLUMNS
from .errors import require
from .names import name
from .projection import converted
from .shapes import array, object_fields
from .wire import scalar

AGGREGATES = ("first", "last", "min", "max", "sum", "count")


def merge_for(raw, source_columns):
    """解析并校验目标表的合并投影声明。"""
    object_fields(raw, ("groups", "aggregates"))
    groups = []
    for item in array(raw["groups"], 1, COLUMNS):
        object_fields(item, ("column",), ("cast",))
        column = name(item["column"])
        require(column in source_columns, "merge_column", "合并分组引用不存在的源列。", column=column)
        groups.append({"column": column, "cast": item.get("cast", "keep")})
    require(len({g["column"] for g in groups}) == len(groups), "merge_column", "合并分组列重复。")
    aggregates = []
    for item in array(raw["aggregates"], 1, COLUMNS):
        object_fields(item, ("name", "column", "aggregate"), ("cast",))
        target = name(item["name"])
        rule = item["aggregate"]
        require(rule in AGGREGATES, "merge_aggregate", "不支持的合并规则。", aggregate=rule)
        column = name(item["column"])
        require(column in source_columns, "merge_column", "聚合引用不存在的源列。", column=column)
        require(not any(g["column"] == column for g in groups), "merge_column", "聚合列不能与分组列重复。", column=column)
        aggregates.append({"name": target, "column": column, "aggregate": rule, "cast": item.get("cast", "keep")})
    names = [g["column"] for g in groups] + [a["name"] for a in aggregates]
    require(len(set(names)) == len(names), "merge_column", "合并目标列名称重复。")
    return {"groups": groups, "aggregates": aggregates}


def group_rows(rows, positions):
    """按分组列位置稳定分箱，保持来源主键顺序。"""
    boxes = {}
    order = []
    for row in rows:
        token = tuple(row[i] for i in positions)
        if token not in boxes:
            boxes[token] = []
            order.append(token)
        boxes[token].append(row)
    return [(token, boxes[token]) for token in order]


def aggregate_value(rule, values):
    if rule == "count":
        return len(values)
    present = [value for value in values if value is not None]
    if rule in {"first", "last"}:
        if not present:
            return None
        return present[0] if rule == "first" else present[-1]
    if not present:
        return None
    if rule == "sum":
        total = present[0]
        for value in present[1:]:
            total = total + value
        return total
    return min(present) if rule == "min" else max(present)


def build_merged(group_rows, table, origin):
    """从一个来源行分组构造合并目标行，group_rows 为原始来源行（按源列顺序）。"""
    source_columns = [f["name"] for f in origin["columns"]]
    rows = [dict(zip(source_columns, row)) for row in group_rows]
    merge = table["merge"]
    group_cols = {g["column"]: g for g in merge["groups"]}
    agg_cols = {a["name"]: a for a in merge["aggregates"]}
    product = []
    for field in table["columns"]:
        target = field["name"]
        if target in agg_cols:
            spec = agg_cols[target]
            value = aggregate_value(spec["aggregate"], [row[spec["column"]] for row in rows])
            if value is not None:
                value = converted(value, spec["cast"])
        elif target in group_cols:
            spec = group_cols[target]
            value = converted(rows[0][spec["column"]], spec["cast"])
        else:
            raise AssertionError("合并表的每一列都必须来自分组或聚合声明。")
        product.append(value)
    return product


def origin_key(row, origin):
    columns = [f["name"] for f in origin["columns"]]
    positions = [columns.index(key) for key in origin["primary_key"]]
    return [scalar(row[i]) for i in positions]
