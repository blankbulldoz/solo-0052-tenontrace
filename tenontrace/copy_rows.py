import sqlite3
from collections import Counter

from .ddl import insert_sql
from .errors import DomainError
from .fingerprints import RowEvidence
from .projection import projected
from .rows import read_rows
from .wire import scalar


def source_columns(table, columns):
    by_name = {column["name"]: column for column in table["columns"]}
    return [by_name[column]["from"]["column"] for column in columns]


def _rewrite(table, values, rules, collapse):
    """按这一代生效的映射改写来源值，返回新副本与命中记录。

    collapse 是父表折叠：其旧写法行由调用方丢弃，不在此改写。
    """
    product = dict(values)
    marks = []
    if collapse:
        fields = source_columns(table, collapse["columns"])
        before = tuple(product[field] for field in fields)
        if before in collapse["map"]:
            return product, [{"columns": list(collapse["columns"]), "from": list(before),
                              "to": list(collapse["map"][before]), "collapse": True}]
    for rule in rules:
        fields = source_columns(table, rule["columns"])
        before = tuple(product[field] for field in fields)
        after = rule["map"].get(before, before)
        if before != after:
            for field, value in zip(fields, after):
                product[field] = value
            marks.append({"columns": list(rule["columns"]), "from": list(before),
                          "to": list(after), "collapse": False})
    return product, marks


def copy_table(source, target, table, origin, converge=None, collapse=None):
    columns = [f["name"] for f in origin["columns"]]
    keys = origin["primary_key"]
    key_positions = [columns.index(key) for key in keys]
    sql = insert_sql(table)
    evidence = RowEvidence()
    rules = converge or []
    rewrites = Counter()
    folded = Counter()
    for row in read_rows(source, table["source"], columns, keys):
        values = dict(zip(columns, row))
        try:
            values, marks = _rewrite(table, values, rules, collapse)
            for mark in marks:
                if mark["collapse"]:
                    folded[json_columns(mark["columns"])] += 1
                else:
                    rewrites[json_columns(mark["columns"])] += 1
            if any(mark["collapse"] for mark in marks):
                continue
            output = []
            for field in table["columns"]:
                try:
                    output.append(projected(field, values, key=field["name"] in table["key"]))
                except DomainError as exc:
                    exc.details["column"] = field["name"]
                    raise
            target.execute(sql, output)
            evidence.add(output)
        except (DomainError, sqlite3.IntegrityError) as exc:
            if not isinstance(exc, DomainError):
                exc = DomainError("target_key", "目标主键或行约束冲突。", details={"sqlite": str(exc)})
            exc.details.update(target=table["name"], source=table["source"],
                               source_key=[scalar(row[i]) for i in key_positions])
            raise exc from None
    return {**evidence.result(), "converged": {key: rewrites[key] for key in sorted(rewrites)},
            "folded": {key: folded[key] for key in sorted(folded)}}


def json_columns(columns):
    return ",".join(columns)
