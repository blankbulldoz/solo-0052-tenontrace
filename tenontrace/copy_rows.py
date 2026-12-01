import sqlite3

from .ddl import insert_sql
from .errors import DomainError
from .fingerprints import RowEvidence
from .projection import generated, projected
from .rows import read_rows
from .wire import scalar


def stored_row(target, table, product):
    """按计划列序重读刚写入的行，取回由 SQLite 求值的生成列。"""
    predicate = " AND ".join(f'"{key}" IS ?' for key in table["key"])
    return target.execute(f'SELECT * FROM "{table["name"]}" WHERE {predicate}',
                          [product[key] for key in table["key"]]).fetchone()


def copy_table(source, target, table, origin):
    columns = [f["name"] for f in origin["columns"]]
    keys = origin["primary_key"]
    key_positions = [columns.index(key) for key in keys]
    derived = any(generated(field) for field in table["columns"])
    sql = insert_sql(table)
    base = [f["name"] for f in table["columns"] if not generated(f)]
    evidence = RowEvidence()
    for row in read_rows(source, table["source"], columns, keys):
        values = dict(zip(columns, row))
        try:
            product = []
            for field in table["columns"]:
                if generated(field):
                    continue
                try:
                    product.append(projected(field, values, key=field["name"] in table["key"]))
                except DomainError as exc:
                    exc.details["column"] = field["name"]
                    raise
            target.execute(sql, product)
            if derived:
                # 生成列由 SQLite 求值；按计划列序重读整行，证据才包含派生值。
                evidence.add(stored_row(target, table, dict(zip(base, product))))
            else:
                evidence.add(product)
        except (DomainError, sqlite3.IntegrityError) as exc:
            if not isinstance(exc, DomainError):
                exc = DomainError("target_key", "目标主键或行约束冲突。", details={"sqlite": str(exc)})
            exc.details.update(target=table["name"], source=table["source"],
                               source_key=[scalar(row[i]) for i in key_positions])
            raise exc from None
    return evidence.result()
