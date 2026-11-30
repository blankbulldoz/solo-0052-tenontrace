import sqlite3

from .ddl import insert_sql
from .errors import DomainError
from .fingerprints import RowEvidence
from .names import quote
from .projection import projected
from .rows import read_rows
from .wire import scalar


def inserted_fields(table):
    return [f for f in table["columns"]
            if not (f.get("generated") and f["generated"]["strategy"] == "preserve")]


def copy_table(source, target, table, origin):
    columns = [f["name"] for f in origin["columns"]]
    keys = origin["primary_key"]
    key_positions = [columns.index(key) for key in keys]
    sql = insert_sql(table)
    fields = inserted_fields(table)
    preserved = {f["name"] for f in table["columns"]} - {f["name"] for f in fields}
    target_names = [f["name"] for f in table["columns"]]
    key_lookup = " AND ".join(f"{quote(key)}=?" for key in table["key"])
    select_sql = (f"SELECT {', '.join(quote(n) for n in target_names)} "
                  f"FROM {quote(table['name'])} WHERE {key_lookup}")
    evidence = RowEvidence()
    for row in read_rows(source, table["source"], columns, keys):
        values = dict(zip(columns, row))
        try:
            product = []
            for field in table["columns"]:
                if field["name"] in preserved:
                    continue
                try:
                    product.append(projected(field, values, key=field["name"] in table["key"]))
                except DomainError as exc:
                    exc.details["column"] = field["name"]
                    raise
            target.execute(sql, product)
            lookup = [product[fields.index(next(f for f in fields if f["name"] == key))]
                      for key in table["key"]]
            full_row = target.execute(select_sql, lookup).fetchone()
            evidence.add(full_row)
        except (DomainError, sqlite3.IntegrityError) as exc:
            if not isinstance(exc, DomainError):
                exc = DomainError("target_key", "目标主键或行约束冲突。", details={"sqlite": str(exc)})
            exc.details.update(target=table["name"], source=table["source"],
                               source_key=[scalar(row[i]) for i in key_positions])
            raise exc from None
    return evidence.result()
