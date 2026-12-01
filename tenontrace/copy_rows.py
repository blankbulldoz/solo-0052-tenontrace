import sqlite3

from .ddl import insert_sql
from .errors import DomainError
from .fingerprints import RowEvidence
from .projection import projected
from .rows import read_rows
from .wire import scalar


def copy_table(source, target, table, origin):
    columns = [f["name"] for f in origin["columns"]]
    keys = origin["primary_key"]
    key_positions = [columns.index(key) for key in keys]
    rows = read_rows(source, table["source"], columns, keys)
    return load_rows(target, table, origin, rows, columns, keys, key_positions)


def load_rows(target, table, origin, rows, columns, keys, key_positions):
    sql = insert_sql(table)
    evidence = RowEvidence()
    for row in rows:
        values = dict(zip(columns, row))
        try:
            product = []
            for field in table["columns"]:
                try:
                    product.append(projected(field, values, key=field["name"] in table["key"]))
                except DomainError as exc:
                    exc.details["column"] = field["name"]
                    raise
            target.execute(sql, product)
            evidence.add(product)
        except (DomainError, sqlite3.IntegrityError) as exc:
            if not isinstance(exc, DomainError):
                exc = DomainError("target_key", "目标主键或行约束冲突。", details={"sqlite": str(exc)})
            exc.details.update(target=table["name"], source=table["source"],
                               source_key=[scalar(row[i]) for i in key_positions])
            raise exc from None
    return evidence.result()
