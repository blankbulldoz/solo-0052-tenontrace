import sqlite3

from .ddl import insert_sql
from .errors import DomainError
from .fingerprints import RowEvidence
from .merging import build_merged, group_rows, origin_key
from .projection import projected
from .rows import read_rows
from .wire import scalar


def copy_table(source, target, table, origin):
    columns = [f["name"] for f in origin["columns"]]
    keys = origin["primary_key"]
    key_positions = [columns.index(key) for key in keys]
    if table.get("merge"):
        return copy_merged(source, target, table, origin, columns, key_positions)
    sql = insert_sql(table)
    evidence = RowEvidence()
    target_key_positions = [f["name"] for f in table["columns"]]
    key_indexes = [target_key_positions.index(key) for key in table["key"]]
    key_map = table.get("key_map")
    for row in read_rows(source, table["source"], columns, keys):
        values = dict(zip(columns, row))
        try:
            product = []
            for field in table["columns"]:
                try:
                    product.append(projected(field, values, key=field["name"] in table["key"]))
                except DomainError as exc:
                    exc.details["column"] = field["name"]
                    raise
            if key_map:
                product = apply_key_map(product, target_key_positions, values, key_map)
            if table.get("value_map"):
                product = apply_value_map(product, target_key_positions, values,
                                          table["value_map"], origin)
            body = [value for index, value in enumerate(product) if index not in key_indexes]
            target.execute(sql, product)
            evidence.record(product, [product[i] for i in key_indexes],
                            [{"source_table": table["source"], "source_key": origin_key(row, origin)}],
                            body_values=body)
        except (DomainError, sqlite3.IntegrityError) as exc:
            if not isinstance(exc, DomainError):
                exc = DomainError("target_key", "目标主键或行约束冲突。", details={"sqlite": str(exc)})
            exc.details.update(target=table["name"], source=table["source"],
                               source_key=[scalar(row[i]) for i in key_positions])
            raise exc from None
    return evidence.result()


def apply_key_map(product, field_names, values, key_map):
    for target_name, rule in key_map.items():
        position = field_names.index(target_name)
        old = values[rule["source_column"]]
        token = str(old) if type(old) is int else old
        if token not in rule["values"]:
            raise DomainError("key_map", "来源行没有对应的换键新值。",
                              details={"column": target_name, "source_value": scalar(old)})
        product[position] = rule["values"][token]
    return product


def apply_value_map(product, field_names, values, value_map, origin):
    pk = origin["primary_key"][0]
    old = values[pk]
    token = str(old) if type(old) is int else old
    for target_name, rule in value_map.items():
        if token in rule["values"]:
            product[field_names.index(target_name)] = rule["values"][token]
    return product


def copy_merged(source, target, table, origin, columns, key_positions):
    sql = insert_sql(table)
    evidence = RowEvidence()
    field_names = [f["name"] for f in table["columns"]]
    key_indexes = [field_names.index(key) for key in table["key"]]
    group_indexes = [columns.index(g["column"]) for g in table["merge"]["groups"]]
    rows = list(read_rows(source, table["source"], columns, origin["primary_key"]))
    try:
        for _, group in group_rows(rows, group_indexes):
            product = build_merged(group, table, origin)
            body = [value for index, value in enumerate(product) if index not in key_indexes]
            target.execute(sql, product)
            evidence.record(product, [product[i] for i in key_indexes],
                            [{"source_table": table["source"], "source_key": origin_key(row, origin)}
                             for row in group], body_values=body)
    except (DomainError, sqlite3.IntegrityError) as exc:
        if not isinstance(exc, DomainError):
            exc = DomainError("target_key", "目标主键或行约束冲突。", details={"sqlite": str(exc)})
        exc.details.update(target=table["name"], source=table["source"])
        raise exc from None
    return evidence.result()
